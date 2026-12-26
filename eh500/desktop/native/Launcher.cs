using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;
using System.Reflection;
[assembly: AssemblyTitle("EH500 Connect")]
[assembly: AssemblyProduct("EH500 Connect")]
[assembly: AssemblyVersion("0.2.2.0")]
class Launcher {
    [STAThread]
    static int Main(string[] args) {
        bool test=args.Length==1 && args[0]=="--self-test";
        string root=BuildRuntime.Project;
        string path=Path.Combine(root,"desktop","app.py");
        try {
            if(!File.Exists(path)) throw new FileNotFoundException("请把启动器和 desktop 文件夹放在一起。");
            string python=BuildRuntime.Interpreter;
            bool tray=args.Length==1 && args[0]=="--tray";
            var start=new ProcessStartInfo(python,"-B -X utf8 \""+path+"\""+(test?" --self-test":tray?" --tray":""));
            start.WorkingDirectory=root;
            start.UseShellExecute=false;
            start.CreateNoWindow=true;
            start.WindowStyle=test ? ProcessWindowStyle.Hidden : ProcessWindowStyle.Normal;
            using(var p=Process.Start(start)) {
                if(test) {
                    if(!p.WaitForExit(60000))return 2;
                    return p.ExitCode;
                }
                if(p.WaitForExit(14000) && p.ExitCode==3)
                    throw new Exception("后台窗口没有确认显示，请在托盘退出旧版 EH500 Connect 后再启动。");
                if(p.HasExited && p.ExitCode!=0)
                    throw new Exception("无法启动，请检查 %LOCALAPPDATA%\\EH500 Connect\\error.log。");
            }
            return 0;
        } catch(Exception e) {
            if(!test)MessageBox.Show(e.Message,"EH500 Connect",MessageBoxButtons.OK,MessageBoxIcon.Warning);
            return 1;
        }
    }
}
