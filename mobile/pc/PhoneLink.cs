using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

class PhoneLink {
    const int Port = 5174;
    static readonly SemaphoreSlim slots = new SemaphoreSlim(16);
    static X509Certificate2 cert;
    static byte[] secret;
    static int reader, pid;
    static bool Private(IPAddress ip) {
        byte[] a = ip.GetAddressBytes();
        return a.Length == 4 && (a[0]==10 || a[0]==172 && a[1]>=16 && a[1]<=31 || a[0]==192 && a[1]==168);
    }
    static int Health(int port) {
        var request=(HttpWebRequest)WebRequest.Create("http://127.0.0.1:"+port+"/__nexus_ui_health");
        request.Timeout=1800; request.Proxy=null; request.AllowAutoRedirect=false;
        using (var response=request.GetResponse())
        using (var input=new StreamReader(response.GetResponseStream())) {
            var info=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(input.ReadToEnd());
            if ((string)info["service"]!="nexus-production-ui") throw new Exception("Reader check failed.");
            return Convert.ToInt32(info["pid"]);
        }
    }
    static void Locate() {
        var root=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"NEXUSDungeon","UserData","logs","reader.log");
        if (File.Exists(root)) {
            using (var file=new FileStream(root,FileMode.Open,FileAccess.Read,FileShare.ReadWrite))
            using (var log=new StreamReader(file)) {
                var hits=Regex.Matches(log.ReadToEnd(),@"NEXUS production UI on http://127\.0\.0\.1:(\d+)");
                if(hits.Count>0) reader=Int32.Parse(hits[hits.Count-1].Groups[1].Value);
            }
        }
        if(reader!=0) try { pid=Health(reader); return; } catch {}
        reader=5173; pid=Health(reader);
    }
    static string Hex(byte[] value) { return BitConverter.ToString(value).Replace("-",""); }
    static async Task Handle(TcpClient peer) {
        try {
            using (peer)
            using (var tls=new SslStream(peer.GetStream(),false)) {
                peer.NoDelay=true;
                using (var timeout=new Timer(_=>peer.Close(),null,12000,Timeout.Infinite)) {
                    await tls.AuthenticateAsServerAsync(cert,false,SslProtocols.Tls12,false);
                    var proof=new byte[secret.Length];
                    for(int p=0;p<proof.Length;) {
                        int n=await tls.ReadAsync(proof,p,proof.Length-p);
                        if(n==0) return;
                        p+=n;
                    }
                    int diff=0;
                    for(int i=0;i<proof.Length;i++) diff|=proof[i]^secret[i];
                    if(diff!=0) return;
                }
                using(var local=new TcpClient()) {
                    if (Health(reader)!=pid) return;
                    await local.ConnectAsync(IPAddress.Loopback,reader);
                    local.NoDelay=true;
                    using (var app=local.GetStream()) {
                        await tls.WriteAsync(new byte[]{1},0,1);
                        await Task.WhenAny(tls.CopyToAsync(app,16384),app.CopyToAsync(tls,16384));
                    }
                }
            }
        } catch(Exception err) {
#if FIXTURE
            Console.Error.WriteLine(err.Message+" "+err.InnerException);
#endif
            peer.Close();
        }
        finally { slots.Release(); }
    }
    public static void Main(string[] args) {
        try {
            Console.Title="NEXUS Dungeon | Phone link";
            Console.WriteLine("NEXUS DUNGEON    /    PHONE LINK\n");
#if FIXTURE
            reader=Int32.Parse(Environment.GetEnvironmentVariable("NEXUS_TEST_PORT"));
            pid=Health(reader);
#else
            try {
                if (args.Length == 2 && args[0] == "--reader") {
                    reader = Int32.Parse(args[1]);
                    if (reader < 1024 || reader > 65535) throw new ArgumentException();
                    pid = Health(reader);
                } else Locate();
            } catch { throw new Exception("Open NEXUS Dungeon and select Play first. Keep the reader open, then start Phone Link again."); }
#endif
            var addresses=new List<IPAddress>();
#if FIXTURE
            addresses.Add(IPAddress.Loopback);
#else
            if(args.Length==1 && args[0]=="--usb") addresses.Add(IPAddress.Loopback);
            else foreach(var adapter in NetworkInterface.GetAllNetworkInterfaces()) {
                if(adapter.OperationalStatus!=OperationalStatus.Up || adapter.GetIPProperties().GatewayAddresses.Count==0) continue;
                foreach(var a in adapter.GetIPProperties().UnicastAddresses)
                    if(Private(a.Address)) addresses.Add(a.Address);
            }
#endif
            if(addresses.Count==0) throw new Exception("Connect the PC to trusted home Wi-Fi or Ethernet first.");
            int index=0;
            if(addresses.Count>1) {
                for(int i=0;i<addresses.Count;i++) Console.WriteLine("{0}   {1}",i+1,addresses[i]);
                Console.Write("Choose your home network number: ");
                index=Int32.Parse(Console.ReadLine())-1;
            }
            byte[] random=new byte[8];
            using(var rng=RandomNumberGenerator.Create()) rng.GetBytes(random);
            secret=Encoding.ASCII.GetBytes(Hex(random));
            using(var key=new RSACng(2048)) {
                var req=new CertificateRequest("CN=NEXUS Phone Link",key,HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1);
                using(var issued=req.CreateSelfSigned(DateTimeOffset.UtcNow.AddDays(-1),DateTimeOffset.UtcNow.AddDays(7)))
                using(cert=new X509Certificate2(issued.Export(X509ContentType.Pfx)))
                using(var hash=SHA256.Create()) {
                    string code=Hex(hash.ComputeHash(cert.RawData)).Substring(0,16)+Hex(random);
                    var server=new TcpListener(addresses[index],Port);
                    server.Start(16);
                    if(IPAddress.IsLoopback(addresses[index])) Console.WriteLine("Keep USB connected. Choose Play from PC on the phone.");
                    else Console.WriteLine("On the phone, choose Play from PC on the same trusted Wi-Fi.");
                    if(!IPAddress.IsLoopback(addresses[index])) Console.WriteLine("If Windows asks, allow access on private networks only.\n");
                    Console.WriteLine("PC address     "+addresses[index]);
                    Console.WriteLine("Pairing code   "+Regex.Replace(code,".{4}","$0 ").Trim());
                    Console.WriteLine("\nThis code gives full reader access. Keep it private.\nClose this window to disconnect.");
                    var process=Process.GetProcessById(pid);
                    while(!process.HasExited) {
                        if(!server.Pending()){Thread.Sleep(50);continue;}
                        var peer=server.AcceptTcpClient();
                        var ip=((IPEndPoint)peer.Client.RemoteEndPoint).Address;
                        if((!Private(ip) && !IPAddress.IsLoopback(ip)) || !slots.Wait(0)){peer.Close();continue;}
                        Task.Run(()=>Handle(peer));
                    }
                    server.Stop();
                }
            }
        } catch(Exception e) {
            Console.WriteLine(e.Message);
            if(!Console.IsInputRedirected) { Console.WriteLine("Press Enter to close."); Console.ReadLine(); }
            Environment.ExitCode=1;
        }
    }
}
