// 按已配对的经典地址与兴戈广播中的设备标识匹配。新固件的 LE 地址不再与音频地址相同。
using System;
using System.Threading.Tasks;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.Advertisement;
using Windows.Storage.Streams;

internal sealed class EhTarget {
    internal readonly ulong Address;
    internal readonly BluetoothAddressType Kind;
    internal readonly bool Modern;
    internal EhTarget(ulong address, BluetoothAddressType kind, bool modern) {
        Address=address; Kind=kind; Modern=modern;
    }

    internal static bool Matches(ulong classic,byte[] body) {
        if(body.Length<11 || body[0]!=0 || body[1]!=2 || body[2]!=0 || body[3]!=5)return false;
        // 0x0823 广播中的 EDR 标识和 Windows 的 48 位整数都按最高字节在前比较。
        for(int i=0;i<6;i++)
            if((body[i+5]^0xad)!=(byte)(classic>>(8*(5-i))))return false;
        return true;
    }

    internal static async Task<EhTarget> Find(ulong classic,int timeout=5200) {
        var found=new TaskCompletionSource<EhTarget>(TaskCreationOptions.RunContinuationsAsynchronously);
        var watcher=new BluetoothLEAdvertisementWatcher();
        watcher.ScanningMode=BluetoothLEScanningMode.Active;
        watcher.Received+=(sender,e)=>{
            foreach(var ad in e.Advertisement.ManufacturerData) {
                if(ad.CompanyId!=0x0823 || ad.Data.Length<11)continue;
                var b=new byte[ad.Data.Length];
                using (var r=DataReader.FromBuffer(ad.Data))r.ReadBytes(b);
                if(Matches(classic,b)){
                    found.TrySetResult(new EhTarget(e.BluetoothAddress,e.BluetoothAddressType,true));
                    return;
                }
            }
            if(e.BluetoothAddress==classic && e.Advertisement.ManufacturerData.Count>0) {
                foreach(var ad in e.Advertisement.ManufacturerData)
                    if(ad.CompanyId==0xc712)found.TrySetResult(new EhTarget(classic,e.BluetoothAddressType,false));
            }
        };
        try {
            watcher.Start();
            if(await Task.WhenAny(found.Task,Task.Delay(timeout))==found.Task)return await found.Task;
            return null;
        } finally {watcher.Stop();}
    }
}
