// Windows 11 / 原固件 1.0.9。只接入 EH500 的 00FE 服务，不支持任意十六进制指令。
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.Advertisement;
using Windows.Devices.Bluetooth.GenericAttributeProfile;
using Windows.Storage.Streams;

partial class VerifyEh500 {
    readonly object gate = new object();
    readonly List<byte[]> packets = new List<byte[]>();
    GattCharacteristic write, notify;
    byte seq;
#if EH500_DESKTOP
    readonly Stopwatch cooldown = new Stopwatch();
#endif
    byte[] originalMode, originalEq;
    int batteryPct, gameFlag, dualFlag, hdFlag;
    static Guid Id(string value) { return new Guid("0000" + value + "-0000-1000-8000-00805f9b34fb"); }
    static string Hex(byte[] data) { return BitConverter.ToString(data).Replace("-", " "); }
    static void Log(string line) { Console.WriteLine(DateTime.Now.ToString("HH:mm:ss.fff") + " " + line); }
    static void Require(bool ok, string error) { if (!ok) throw new InvalidOperationException(error); }
    static void Check(GattCommunicationStatus status, string what) {
        Require(status == GattCommunicationStatus.Success, what + ": " + status);
    }
    static async Task<T> Finish<T>(Windows.Foundation.IAsyncOperation<T> op) {
        var task = WindowsRuntimeSystemExtensions.AsTask<T>(op);
        if (await Task.WhenAny(task, Task.Delay(9000)) != task) {
            op.Cancel();
            throw new TimeoutException("Bluetooth operation timeout");
        }
        return await task;
    }

    void Receive(GattCharacteristic sender, GattValueChangedEventArgs args) {
        byte[] bytes = new byte[args.CharacteristicValue.Length];
        using (var reader = DataReader.FromBuffer(args.CharacteristicValue)) reader.ReadBytes(bytes);
        // 本轮最长相关正文为 13 字节。按长度解析，不能在 EQ 中间遇到 FF、FE 就分帧。
        lock (gate) {
            int k = 0;
            while (k + 5 <= bytes.Length && bytes[k] == 255) {
                int n = bytes[k+2];
                if (n < 1 || k+n+4 > bytes.Length || bytes[k+3+n] != 170) break;
                if (n <= 13) packets.Add(bytes.Skip(k).Take(n+4).ToArray());
                k += n+4;
            }
            Monitor.PulseAll(gate);
        }
    }

    async Task<byte[]> Exchange(byte[] body, int replyCode, int replySize) {
#if EH500_DESKTOP
        // 将既有的 100 ms 间隔放到下一条请求之前，已确认的读数可立即交给界面。
        if (cooldown.IsRunning) {
            int gap=100-(int)Math.Min(100L,cooldown.ElapsedMilliseconds);
            if (gap>0) await Task.Delay(gap);
        }
#endif
        byte serial = seq++;
        var frame = new byte[body.Length+4];
        frame[0] = 255; frame[1] = serial; frame[2] = (byte)body.Length;
        Array.Copy(body,0,frame,3,body.Length);
        frame[frame.Length-1] = 170;
        lock (gate) packets.Clear();
        Log("TX " + Hex(frame));
        var elapsed = Stopwatch.StartNew();
        using (var w = new DataWriter()) {
            w.WriteBytes(frame);
            Check(await Finish(write.WriteValueAsync(w.DetachBuffer(), GattWriteOption.WriteWithResponse)), "F1 Write");
        }
        bool ack = false;
        bool batteryReport = false;
        byte[] result = null;
        lock (gate) {
            int seen = 0;
            while (true) {
                while (seen < packets.Count) {
                    var packet = packets[seen++];
#if EH500_DESKTOP
                    // 1.0.9 对 FA 0C 查询按请求序号发 FE，却用 00 上报电量。
                    // 仅在本次电量查询窗口接收这个遥测值，不能用它确认任何设置。
                    if (replyCode==0x0C && packet[1]==0 && packet[2]==4 &&
                            packet[3]==0x0C && packet[4]<=100) {
                        var data=packet.Skip(3).Take(4).ToArray();
                        Require(result==null || result.SequenceEqual(data),"Conflicting battery mismatch");
                        result=data;
                        batteryReport=true;
                        continue;
                    }
#endif
                    if (packet[1] != serial) continue;
                    if (packet[2] == 1 && packet[3] == 0xFE) ack = true;
                    if (packet[2] == replySize && packet[3] == replyCode) {
                        var data=packet.Skip(3).Take(replySize).ToArray();
#if EH500_DESKTOP
                        Require(result==null || result.SequenceEqual(data),"Conflicting reply mismatch");
#endif
                        result=data;
                    }
                }
                if (ack && (replyCode < 0 || result != null)) break;
                int ms = 2400 - (int)elapsed.ElapsedMilliseconds;
                if (ms <= 0) throw new TimeoutException("seq=" + serial.ToString("X2") +
                    " ack=" + ack + " matched=" + (result != null) + " validNotifications=" + packets.Count+
                    " seq/length/tag=" + String.Join(",",packets.Select(p=>Hex(p.Skip(1).Take(3).ToArray()))));
                Monitor.Wait(gate, ms);
            }
        }
        string value = replyCode < 0 ? "" : (replyCode == 0x27 ?
            (Encoding.ASCII.GetString(result,1,12) == "SIMGOT EH500" ? " model=EH500" : " model=other") :
            " data=" + Hex(result));
        Log("RX seq=" + serial.ToString("X2") + " FE" + value +
            (batteryReport ? " battery-report=00" : "") + " ms=" + elapsed.ElapsedMilliseconds);
#if EH500_DESKTOP
        cooldown.Restart();
#else
        await Task.Delay(100);
#endif
        return result;
    }

    Task<byte[]> Query(byte code) {
        int size;
        switch (code) {
            case 0x0C: case 0x0D: size=4; break;
            case 0x09: size=3; break;
            case 0x02: size=12; break;
            case 0x27: size=13; break;
            case 0x0E: case 0x3E: case 0x4D: size=2; break;
            default: throw new ArgumentException("Unsupported query");
        }
        return Exchange(new byte[] {0xFA, code}, code, size);
    }

    async Task ReadState() {
        byte[] battery = await Query(0x0C);
        byte[] mode = await Query(0x09);
        byte[] eq = await Query(0x02);
        byte[] version = await Query(0x0D);
        byte[] model = await Query(0x27);
        Require(Encoding.ASCII.GetString(model,1,12) == "SIMGOT EH500", "Unexpected model");
        Require(Hex(version)=="0D 01 00 09", "Unexpected firmware");
        originalMode=mode;
        originalEq=eq;
        Log("BASE battery=" + battery[1] + " mode=" + mode[1] + " level=" + mode[2] + " eq=" + eq[1]);
        batteryPct = battery[1];
        byte[] game = await Query(0x0E), dual = await Query(0x3E), hd = await Query(0x4D);
        gameFlag=game[1]; dualFlag=dual[1]; hdFlag=hd[1];
        Log("SWITCHES " + Hex(game) + " / " + Hex(dual) + " / " + Hex(hd));
    }

    static async Task Refresh(ulong address) {
        // Windows 曾在经典蓝牙已连接的情况下报告 GATT Unreachable。
        // 只等待已配对地址的一次广播响应，不打印地址，不读取其他设备的广播内容。
        var watcher = new BluetoothLEAdvertisementWatcher();
        watcher.ScanningMode = BluetoothLEScanningMode.Active;
        var seen = new TaskCompletionSource<bool>();
        watcher.Received += (s,e) => {
            if (e.BluetoothAddress == address) seen.TrySetResult(true);
        };
        try {
            watcher.Start();
            await Task.WhenAny(seen.Task,Task.Delay(8000));
        } finally { watcher.Stop(); }
        Log("Target advertisement seen=" + seen.Task.IsCompleted);
    }

    async Task Run(string action) {
        ulong address = InspectGatt.PairedAddress();
#if EH500_DESKTOP
        var target=await EhTarget.Find(address);
        if (target==null && action=="inspect") throw new InvalidOperationException("No matching advertisement");
        if (target==null) await Refresh(address);
        else address=target.Address;
        Log("Product advertisement="+(target==null?"unavailable":target.Modern?"EH500":"EH500_OLD"));
        using (var device = await Finish(BluetoothLEDevice.FromBluetoothAddressAsync(address,
                target==null ? BluetoothAddressType.Public : target.Kind))) {
#else
        await Refresh(address);
        using (var device = await Finish(BluetoothLEDevice.FromBluetoothAddressAsync(address,BluetoothAddressType.Public))) {
#endif
            Require(device != null && device.BluetoothAddress == address,"Paired EH500 unavailable");
#if EH500_DESKTOP
            if(target!=null && target.Modern){
                await Modern(device,action=="inspect");
                return;
            }
#endif
            var services = await Finish(device.GetGattServicesAsync(BluetoothCacheMode.Uncached));
            Check(services.Status,"00FE discovery");
            Log("services=" + services.Services.Count + " FE=" + services.Services.Count(s => s.Uuid == Id("00fe")));
            foreach (var other in services.Services.Where(s=>s.Uuid!=Id("00fe"))) other.Dispose();
            using (var service = services.Services.Single(s=>s.Uuid==Id("00fe"))) {
                var list = await Finish(service.GetCharacteristicsAsync(BluetoothCacheMode.Uncached));
                Check(list.Status,"00FE characteristics");
                Log("00FE characteristics=" + list.Characteristics.Count + " F1=" +
                    list.Characteristics.Count(c => c.Uuid == Id("00f1")) + " F2=" +
                    list.Characteristics.Count(c => c.Uuid == Id("00f2")));
                write = list.Characteristics.Single(ch => ch.Uuid == Id("00f1") &&
                    ch.CharacteristicProperties.HasFlag(GattCharacteristicProperties.Write));
                notify = list.Characteristics.Single(ch => ch.Uuid == Id("00f2") &&
                    ch.CharacteristicProperties.HasFlag(GattCharacteristicProperties.Notify));
                notify.ValueChanged += Receive;
                bool subscribed = false;
                try {
                    Check(await Finish(notify.WriteClientCharacteristicConfigurationDescriptorAsync(
                        GattClientCharacteristicConfigurationDescriptorValue.Notify)), "F2 subscribe");
                    subscribed = true;
                    Log("00FE F1 WriteWithResponse F2 Notify subscribed");
                    await Task.Delay(450);
#if EH500_DESKTOP
                    if (action=="inspect") {
                        foreach(byte code in new byte[]{0x0c,0x0d,0x27,9,2,0x0e,0x3e,0x4d})await Query(code);
                        return;
                    }
#endif
                    await ReadState();
#if EH500_DESKTOP
                    await Serve();
#else
                    if (action!="read") await VerifyControls(action);
#endif
                } finally {
                    notify.ValueChanged -= Receive;
                    if (subscribed) {
                        Check(Finish(notify.WriteClientCharacteristicConfigurationDescriptorAsync(
                            GattClientCharacteristicConfigurationDescriptorValue.None)).GetAwaiter().GetResult(), "F2 unsubscribe");
                        Log("F2 unsubscribed");
                    }
                }
            }
        }
    }

    static int Main(string[] args) {
        try {
            Require(args.Length == 1 && new[]{"read","verify","finish","modes"}.Contains(args[0]),
                "Use read, verify, finish or modes");
            new VerifyEh500().Run(args[0]).GetAwaiter().GetResult();
            Log("PASS " + args[0]);
            return 0;
        } catch (Exception e) {
            Log("STOP " + e.GetType().Name + " " + e.HResult.ToString("X8") + " " + e.Message);
            return 1;
        }
    }
}
