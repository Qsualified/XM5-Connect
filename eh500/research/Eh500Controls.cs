using System;
using System.Linq;
using System.Threading.Tasks;

partial class VerifyEh500 {
    // 只使用第三次手机实测过的设置。EQ 发出的参数和回读参数不是同一张表。
    class Step {
        public readonly byte[] command, response;
        public Step(string tx, string rx = null) {
            command = tx.Split(' ').Select(x => Convert.ToByte(x,16)).ToArray();
            response = rx == null ? command : rx.Split(' ').Select(x => Convert.ToByte(x,16)).ToArray();
        }
    }
    static readonly Step[] EqSteps = {
        new Step("02 01 FF 02 FA FC FE FD 02 00 04 04"),
        new Step("02 02 FE FA FA FE FF FF 00 00 FC FB","02 02 00 01 01 00 F2 F3 02 F5 F1 F4"),
        new Step("02 04 01 04 04 FD 02 01 04 00 FE 01","02 04 02 01 01 00 F7 F7 F7 F7 F7 F7"),
        new Step("02 03 01 04 04 FD 02 01 04 00 FE 01","02 03 F6 05 F3 F2 03 01 F5 F6 02 01"),
    };
    static readonly Step[] Modes = {
        new Step("09 01 02"), new Step("09 01 01"), new Step("09 01 00"),
        new Step("09 03 00"), new Step("09 02 00")
    };

    async Task Change(Step step) {
        await Exchange(step.command,-1,0);
        byte[] actual = await Query(step.command[0]);
        Require(actual.SequenceEqual(step.response), "Readback mismatch for " + Hex(step.command));
        Log("CONFIRMED " + Hex(step.response));
    }

    async Task Cycle(Step[] steps, Eh500Audio audio) {
        bool changed = false;
        Exception failure;
        try {
            foreach (Step step in steps) {
                // 只在播放端点保持空闲时往下走，遇到新的音频立即结束这一组并恢复。
                for (int i=0; i<7; i++) {
                    if (audio.Sample()) throw new Exception("Playback started, stopping test");
                    await Task.Delay(70);
                }
                changed = true;
                await Change(step);
                if (step==steps.Last()) changed=false;
            }
            return;
        } catch (Exception e) {
            if (!changed) throw;
            failure=e;
        }
        Log("EARLY STOP. Restoring baseline for this group.");
        try {
            await Change(steps.Last());
            Log("Restored baseline");
        } catch (Exception recovery) {
            throw new Exception(failure.Message + " / RESTORE UNCONFIRMED: " + recovery.Message);
        }
        throw failure;
    }

    static async Task WaitForIdle(Eh500Audio audio) {
        var deadline = DateTime.UtcNow.AddMinutes(4);
        var quiet = System.Diagnostics.Stopwatch.StartNew();
        Log("Waiting for 5s of quiet output before changing settings");
        while (quiet.ElapsedMilliseconds < 5000) {
            if (DateTime.UtcNow > deadline) throw new TimeoutException("Playback active. No settings sent.");
            if (audio.Sample()) quiet.Restart();
            await Task.Delay(110);
        }
        Log("EH500 quiet. Samples=" + audio.Samples + " nonzero=" + audio.Playing);
    }

    async Task VerifyControls(string action) {
        // 仅为此次样本设计。状态发生变化时不再按之前的状态回写。
        Require(originalMode.SequenceEqual(Modes.Last().response) && originalEq.SequenceEqual(EqSteps.Last().response),
                "Starting settings changed. No test writes.");
        var audio = new Eh500Audio();
        await WaitForIdle(audio);
        Require((await Query(0x09)).SequenceEqual(originalMode) && (await Query(0x02)).SequenceEqual(originalEq),
                "Settings changed during wait. No test writes.");
        Log("EH500 output active, no playback detected. Start one control cycle.");
        if (action!="modes") await Cycle(action=="finish" ? EqSteps.Skip(2).ToArray() : EqSteps,audio);
        Require((await Query(0x09)).SequenceEqual(originalMode), "Mode changed, stopping");
        await Cycle(Modes,audio);
        await Task.Delay(700);
        Require((await Query(0x09)).SequenceEqual(originalMode) && (await Query(0x02)).SequenceEqual(originalEq),
                "Final state mismatch");
        audio.Sample();
        Log("RESTORED NORMAL and Classic Hi-Fi. Output active, samples=" + audio.Samples + " nonzero=" + audio.Playing);
    }
}
