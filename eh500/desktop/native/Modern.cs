// 新固件使用独立的 BLE 服务。SDK 在受限的子进程运行，原始包只在私有管道内传递。
using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.GenericAttributeProfile;
using Windows.Foundation;
using Windows.Storage.Streams;

partial class VerifyEh500 {
    async Task Modern(BluetoothLEDevice device,bool inspect) {
        var services=await Finish(device.GetGattServicesAsync(BluetoothCacheMode.Uncached));
        try {
            Check(services.Status,"AE00 discovery");
            var service=services.Services.Single(s=>s.Uuid==Id("ae00"));
            var list=await Finish(service.GetCharacteristicsAsync(BluetoothCacheMode.Uncached));
            Check(list.Status,"AE00 characteristics");
            write=list.Characteristics.Single(c=>c.Uuid==Id("ae01") &&
                 c.CharacteristicProperties.HasFlag(GattCharacteristicProperties.WriteWithoutResponse));
            notify=list.Characteristics.Single(c=>c.Uuid==Id("ae02") &&
                 c.CharacteristicProperties.HasFlag(GattCharacteristicProperties.Notify));
            Check(await Finish(notify.WriteClientCharacteristicConfigurationDescriptorAsync(
                GattClientCharacteristicConfigurationDescriptorValue.Notify)), "AE02 subscribe");
            try {
                Log("AE02 subscribed");
                await RunSdk(inspect);
            } finally {
                try {
                    var status=Finish(notify.WriteClientCharacteristicConfigurationDescriptorAsync(
                        GattClientCharacteristicConfigurationDescriptorValue.None)).GetAwaiter().GetResult();
                    Log("AE02 unsubscribe "+status);
                } catch(Exception e){Log("AE02 unsubscribe "+e.GetType().Name);}
            }
        } finally {foreach(var s in services.Services)s.Dispose();}
    }

    async Task RunSdk(bool inspect) {
        string dir=Path.Combine(BuildRuntime.Project,@"desktop\native");
        string lib=Path.Combine(BuildRuntime.Project,@"vendor\jl-rcsp");
        Require(File.Exists(BuildRuntime.Node) && File.Exists(Path.Combine(dir,"jl-session.cjs")) &&
            File.Exists(Path.Combine(lib,"jl_rcsp_2.2.0_ota.js")), "SDK sdk");
        var start=new ProcessStartInfo {
            FileName=BuildRuntime.Node,WorkingDirectory=dir,UseShellExecute=false,CreateNoWindow=true,
            Arguments="--permission --allow-fs-read=\""+dir+"\" --allow-fs-read=\""+lib+"\" \""+
                Path.Combine(dir,"jl-session.cjs")+"\""+(inspect?" --inspect":""),
            RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true
        };
        start.EnvironmentVariables.Remove("NODE_OPTIONS");
        start.EnvironmentVariables.Remove("NODE_PATH");
        using(var child=Process.Start(start)){
            child.BeginErrorReadLine();
            object gate=new object();
            bool closed=false;
            Action<string> input=line=>{
                lock(gate){
                    if(closed)return;
                    try {child.StandardInput.WriteLine(line);}
                    catch(IOException){closed=true;}
                }
            };
            TypedEventHandler<GattCharacteristic,GattValueChangedEventArgs> handler=(s,e)=>{
                var bytes=new byte[e.CharacteristicValue.Length];
                using(var r=DataReader.FromBuffer(e.CharacteristicValue))r.ReadBytes(bytes);
                input("!"+Convert.ToBase64String(bytes));
            };
            notify.ValueChanged+=handler;
            try {
                if(!inspect) {
                    Action control=()=>{
                        string line;
                        while((line=Console.ReadLine())!=null && line!="close"){
                            if(line=="read" || line=="poll" || line.StartsWith("mode ") || line.StartsWith("eq "))
                                input(line);
                        }
                        input("close");
                    };
                    var reader=Task.Run(control);
                }
                string error=null;
                while(true){
                    string line=await child.StandardOutput.ReadLineAsync();
                    if(line==null)break;
                    if(line.StartsWith("!")){
                        var bytes=Convert.FromBase64String(line.Substring(1));
                        Require(bytes.Length>0 && bytes.Length<=1024,"Invalid packet size");
                        for(int i=0;i<bytes.Length;i+=20){
                            using(var w=new DataWriter()){
                                w.WriteBytes(bytes.Skip(i).Take(20).ToArray());
                                Check(await Finish(write.WriteValueAsync(w.DetachBuffer(),
                                    GattWriteOption.WriteWithoutResponse)), "AE01 Write");
                            }
                        }
                    } else if(line.StartsWith("@ERROR "))error=line.Substring(7);
                    else if(line.StartsWith("@STATE ") || line.StartsWith("RX seq=") ||
                            (inspect && line.StartsWith("INFO ")))Console.WriteLine(line);
                }
                if(error!=null)throw new InvalidOperationException("SDK "+error);
                Require(child.WaitForExit(1200) && child.ExitCode==0,"SDK sdk");
            } finally {
                notify.ValueChanged-=handler;
                lock(gate){closed=true;}
                try { child.StandardInput.Close(); } catch(IOException){}
                if(!child.WaitForExit(500))child.Kill();
            }
        }
    }
}
