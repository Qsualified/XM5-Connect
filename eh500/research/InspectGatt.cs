// 只查本机已配对的 SIMGOT EH500 的服务与属性表。无配对、订阅、读值或写值操作。
using System;
using System.Threading.Tasks;
using Microsoft.Win32;
using Windows.Devices.Bluetooth;
using Windows.Devices.Bluetooth.GenericAttributeProfile;

class InspectGatt {
    internal static ulong PairedAddress() {
        const string path = @"SYSTEM\CurrentControlSet\Services\BTHPORT\Parameters\Devices";
        ulong? match = null;
        using (var devices = Registry.LocalMachine.OpenSubKey(path)) {
            foreach (var id in devices.GetSubKeyNames()) {
                using (var entry = devices.OpenSubKey(id)) {
                    var raw = entry.GetValue("Name") as byte[];
                    if (raw == null || System.Text.Encoding.UTF8.GetString(raw).TrimEnd('\0') != "SIMGOT EH500")
                        continue;
                    // LE 发现后 Windows 会缓存第二个同名条目。只有经典蓝牙设备才可用作音频身份。
                    using(var edr=Registry.LocalMachine.OpenSubKey(
                            @"SYSTEM\CurrentControlSet\Enum\BTHENUM\Dev_"+id)) {
                        if(edr==null)continue;
                    }
                    if (match.HasValue) throw new Exception("Multiple paired EH500 devices");
                    match = Convert.ToUInt64(id, 16);
                }
            }
        }
        if (!match.HasValue) throw new Exception("No paired EH500");
        return match.Value;
    }

    static async Task Inspect() {
        // 手机的 LE 建连事件中对端地址类型为 0，且与电脑已配对地址相同。
        ulong addr = PairedAddress();
        using (var dev = await WindowsRuntimeSystemExtensions.AsTask<BluetoothLEDevice>(
                BluetoothLEDevice.FromBluetoothAddressAsync(addr, BluetoothAddressType.Public))) {
            if (dev == null || dev.BluetoothAddress != addr)
                throw new Exception("Target not in the Windows BLE device cache");
            var result = await WindowsRuntimeSystemExtensions.AsTask<GattDeviceServicesResult>(
                dev.GetGattServicesAsync(BluetoothCacheMode.Uncached));
            Console.WriteLine("EH500 service discovery {0}, count={1}", result.Status, result.Services.Count);
            if (result.Status != GattCommunicationStatus.Success) throw new Exception("Service discovery failed");
            try {
                foreach (var svc in result.Services) {
                    var chars = await WindowsRuntimeSystemExtensions.AsTask<GattCharacteristicsResult>(
                        svc.GetCharacteristicsAsync(BluetoothCacheMode.Uncached));
                    Console.WriteLine("service {0:X4} {1} {2}", svc.AttributeHandle, svc.Uuid, chars.Status);
                    if (chars.Status != GattCommunicationStatus.Success) continue;
                    foreach (var ch in chars.Characteristics) {
                        Console.WriteLine("  characteristic {0:X4} {1} {2}",
                            ch.AttributeHandle, ch.Uuid, ch.CharacteristicProperties);
                    }
                }
            } finally {
                foreach (var svc in result.Services) svc.Dispose();
            }
        }
    }

    static int Main() {
        try {
            var task = Inspect();
            if (Task.WhenAny(task, Task.Delay(25000)).GetAwaiter().GetResult() != task)
                throw new TimeoutException("GATT discovery timed out");
            task.GetAwaiter().GetResult();
            return 0;
        } catch (Exception e) {
            Console.Error.WriteLine("{0} {1:X8}: {2}", e.GetType().Name, e.HResult, e.Message);
            return 1;
        }
    }
}
