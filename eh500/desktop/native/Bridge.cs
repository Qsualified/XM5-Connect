// 私有管道只接受固定操作。查询或写入失败立即结束会话，由 UI 重新读取，不重放用户指令。
using System;
using System.Linq;
using System.Threading.Tasks;

partial class VerifyEh500 {
    void State() {
        Require(originalMode[1]>=1 && originalMode[1]<=3 && originalMode[2]<=2 &&
            originalEq[1]>=1 && originalEq[1]<=4 && batteryPct<=100, "Unsupported status");
        Require(EqSteps.Any(step=>originalEq.SequenceEqual(step.response)), "EQ status mismatch");
        Require(gameFlag<=1 && dualFlag<=1 && hdFlag<=1,"Switch status mismatch");
        Console.WriteLine("@STATE {0} {1} {2} {3} {4} {5} {6}",batteryPct,originalMode[1],
            originalMode[2],originalEq[1],gameFlag,dualFlag,hdFlag);
    }

    async Task Serve() {
        State();
        while (true) {
            string line=Console.ReadLine();
            if (line==null || line=="close") return;
            var fields=line.Split(' ');
            if (line=="read") {
                await ReadState();
            } else if (line=="poll") {
                originalMode=await Query(9);
                originalEq=await Query(2);
                batteryPct=(await Query(12))[1];
            } else if (fields.Length==2 && fields[0]=="eq") {
                int id=int.Parse(fields[1]);
                Step target=EqSteps.Single(s=>s.command[1]==id);
                if(originalEq[1]!=id) await Exchange(target.command,-1,0);
                originalEq=await Query(2);
                Require(originalEq.SequenceEqual(target.response),"EQ readback mismatch");
            } else if (fields.Length==3 && fields[0]=="mode") {
                byte mode=byte.Parse(fields[1]);
                Require(mode>=1 && mode<=3,"Bad mode");
                byte level=mode==1 ? byte.Parse(fields[2]) : originalMode[2];
                Require(level<=2,"Bad level");
                var target=new byte[]{9,mode,level};
                if(!originalMode.SequenceEqual(target)) await Exchange(target,-1,0);
                originalMode=await Query(9);
                Require(originalMode.SequenceEqual(target),"Mode readback mismatch");
            } else throw new ArgumentException("Invalid request");
            State();
        }
    }

    static async Task ConnectDesktop(bool inspect) {
        var elapsed=System.Diagnostics.Stopwatch.StartNew();
        for (int attempt=0; ;attempt++) {
            var link=new VerifyEh500();
            try {
                await link.Run(inspect?"inspect":"desktop");
                return;
            } catch (InvalidOperationException ex) {
                // 只重建尚未订阅的失效句柄。写入、通知和回读一律不重放。
                if (attempt>=2 || elapsed.ElapsedMilliseconds>16000 || link.notify!=null ||
                    (ex.Message!="00FE discovery: Unreachable" &&
                     ex.Message!="00FE characteristics: Unreachable" &&
                     ex.Message!="AE00 discovery: Unreachable" &&
                     ex.Message!="AE00 characteristics: Unreachable" &&
                     ex.Message!="Paired EH500 unavailable")) throw;
                Log("GATT reopen "+(attempt+1)+" after "+ex.Message);
            }
            await Task.Delay(650*(attempt+1));
        }
    }

    internal static int Desktop(bool inspect=false) {
        try {
            ConnectDesktop(inspect).GetAwaiter().GetResult();
            return 0;
        } catch(Exception e) {
            string msg=e.Message;
            string code=msg.StartsWith("SDK ") ? msg.Substring(4) :
                msg.Contains("firmware") ? "firmware" :
                msg.Contains("paired") ? "pair" : msg.Contains("mismatch") ? "reply" :
                msg.Contains("timeout") || e is TimeoutException ? "timeout" : "offline";
            Console.WriteLine("@ERROR " + code);
            Console.Error.WriteLine(e.GetType().Name+" "+e.HResult.ToString("X8")+" "+msg);
            return 1;
        }
    }
}
class Bridge {
    static int Main(string[] args) { return VerifyEh500.Desktop(args.Length==1 && args[0]=="--inspect"); }
}
