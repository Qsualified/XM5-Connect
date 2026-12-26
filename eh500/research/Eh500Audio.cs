// 只查看 EH500 播放端点的启用状态和峰值是否为零。不录音、不打开麦克风、不改音量。
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32;
using System.Threading;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class AudioDevices {}

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IDevices {
    void EnumAudioEndpoints(int flow, uint mask, out IntPtr list);
    void GetDefaultAudioEndpoint(int flow, int role, out IEndpoint endpoint);
    void GetDevice([MarshalAs(UnmanagedType.LPWStr)] string id, out IEndpoint endpoint);
}
[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IEndpoint {
    void Activate(ref Guid iid, uint context, IntPtr parameters,
        [MarshalAs(UnmanagedType.IUnknown)] out object result);
    void OpenPropertyStore(uint mode, out IntPtr store);
    void GetId([MarshalAs(UnmanagedType.LPWStr)] out string id);
    void GetState(out uint state);
}
[ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPeak {
    void GetPeakValue(out float level);
}

class Eh500Audio {
    IEndpoint endpoint;
    IPeak meter;
    public int Samples, Playing;

    public Eh500Audio() {
        string found = null;
        using (var root = Registry.LocalMachine.OpenSubKey(@"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render")) {
            foreach (string id in root.GetSubKeyNames()) {
                using (var item = root.OpenSubKey(id)) {
                    if ((int)item.GetValue("DeviceState",0) != 1) continue;
                    using (var props = item.OpenSubKey("Properties")) {
                        foreach (string key in props.GetValueNames()) {
                            string value = props.GetValue(key) as string;
                            if (value==null || value.IndexOf("EH500",StringComparison.OrdinalIgnoreCase)<0) continue;
                            if (found!=null) throw new Exception("Multiple active EH500 audio outputs");
                            found = id;
                            break;
                        }
                    }
                }
            }
        }
        if (found == null) throw new Exception("No active EH500 render endpoint");
        var devices = (IDevices)new AudioDevices();
        devices.GetDevice("{0.0.0.00000000}." + found,out endpoint);
        var iid = typeof(IPeak).GUID;
        object level;
        endpoint.Activate(ref iid,23,IntPtr.Zero,out level);
        meter = (IPeak)level;
    }
    public bool Sample() {
        uint state;
        endpoint.GetState(out state);
        if (state != 1) throw new Exception("EH500 render endpoint no longer active");
        float level;
        meter.GetPeakValue(out level);
        Samples++;
        if (level > 0) Playing++;
        return level > 0;
    }
    public static int Main() {
        try {
            var audio = new Eh500Audio();
            for (int i=0;i<45;i++) { audio.Sample(); Thread.Sleep(70); }
            Console.WriteLine("EH500 output active. Samples={0} nonzero={1}",audio.Samples,audio.Playing);
            return 0;
        } catch (Exception e) {
            Console.Error.WriteLine("{0:X8} {1}",e.HResult,e.Message);
            return 1;
        }
    }
}
