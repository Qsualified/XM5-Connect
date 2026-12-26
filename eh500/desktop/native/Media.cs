// 系统媒体会话。通过管道传回当前播放标题和歌手，不写入临时音频或访问播放器缓存。
using System;
using System.Threading.Tasks;
using Windows.Media.Control;
using Windows.Storage.Streams;
using System.Text;

class Media {
    static string Encode(string text) { return Convert.ToBase64String(Encoding.UTF8.GetBytes(text??"")); }
    static async Task Loop() {
        var manager=await WindowsRuntimeSystemExtensions.AsTask<GlobalSystemMediaTransportControlsSessionManager>(
            GlobalSystemMediaTransportControlsSessionManager.RequestAsync());
        string prev="";
        while(true) {
            string cmd=Console.ReadLine();
            if (cmd==null || cmd=="close") return;
            try {
                var s=manager.GetCurrentSession();
                if (s==null) { Console.WriteLine("NONE");prev=""; continue; }
                if (cmd=="toggle") await WindowsRuntimeSystemExtensions.AsTask<bool>(s.TryTogglePlayPauseAsync());
                if (cmd=="next") await WindowsRuntimeSystemExtensions.AsTask<bool>(s.TrySkipNextAsync());
                if (cmd=="prev") await WindowsRuntimeSystemExtensions.AsTask<bool>(s.TrySkipPreviousAsync());
                var p=await WindowsRuntimeSystemExtensions.AsTask<GlobalSystemMediaTransportControlsSessionMediaProperties>(s.TryGetMediaPropertiesAsync());
                bool playing=s.GetPlaybackInfo().PlaybackStatus==GlobalSystemMediaTransportControlsSessionPlaybackStatus.Playing;
                var key=Encode(p.Title)+" "+Encode(p.Artist);
                Console.WriteLine("TRACK " + (playing?"1 ":"0 ") + key);
                if (prev!=key && p.Thumbnail!=null) {
                    prev=key;
                    using (var img=await WindowsRuntimeSystemExtensions.AsTask<IRandomAccessStreamWithContentType>(p.Thumbnail.OpenReadAsync())) {
                        if(img.Size>0 && img.Size<1024*1024) {
                            using(var reader=new DataReader(img)) {
                                uint n=await WindowsRuntimeSystemExtensions.AsTask<uint>(reader.LoadAsync((uint)img.Size));
                                byte[] b=new byte[n]; reader.ReadBytes(b);
                                Console.WriteLine("COVER "+Convert.ToBase64String(b));
                            }
                        }
                    }
                }
            } catch (Exception) { Console.WriteLine("UNAVAILABLE"); }
        }
    }
    static int Main() {
        try { Loop().GetAwaiter().GetResult();return 0; }
        catch(Exception) { return 1; }
    }
}
