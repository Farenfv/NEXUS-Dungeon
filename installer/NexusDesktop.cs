using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// The web content gets no desktop API or host objects. Python owns the services.
internal sealed class NexusDesktop : Form
{
    private readonly Uri origin;
    private readonly string profile;
    private readonly bool smoke;
    private readonly bool launcher;
    private readonly WebView2 view = new WebView2 { Dock = DockStyle.Fill };
    private int outcome = 0;
    private Process phoneLink;

    [DllImport("user32.dll")]
    private static extern bool SetForegroundWindow(IntPtr handle);
    [DllImport("user32.dll")]
    private static extern bool ShowWindow(IntPtr handle, int command);

    private void ConnectMobile()
    {
        try
        {
            if (phoneLink != null && !phoneLink.HasExited)
            {
                phoneLink.Refresh();
                var handle = phoneLink.MainWindowHandle;
                if (handle != IntPtr.Zero)
                {
                    ShowWindow(handle, 9);
                    SetForegroundWindow(handle);
                }
                else MessageBox.Show(this, "Phone Link is open. Select it on the taskbar to see your code.", Text);
                return;
            }
            if (phoneLink != null) phoneLink.Dispose();
            var helper = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "NEXUS-Phone-Link.exe");
            phoneLink = Process.Start(new ProcessStartInfo(helper, "--reader " + origin.Port)
                { UseShellExecute = true, WorkingDirectory = AppDomain.CurrentDomain.BaseDirectory });
        }
        catch (Exception e)
        {
            MessageBox.Show(this, "Could not open Phone Link. " + e.Message, Text);
        }
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

    private NexusDesktop(Uri origin, string profile, bool smoke, bool launcher)
    {
        this.origin = origin;
        this.profile = profile;
        this.smoke = smoke;
        this.launcher = launcher;
        Text = launcher ? "NEXUS Dungeon Launcher" : "NEXUS Dungeon";
        Size = launcher ? new Size(1100, 720) : new Size(1250, 850);
        MinimumSize = launcher ? new Size(880, 600) : new Size(560, 460);
        if (launcher)
        {
            // Midnight Black behind the page so the window never flashes white.
            BackColor = Color.FromArgb(8, 9, 13);
            view.DefaultBackgroundColor = Color.FromArgb(255, 8, 9, 13);
        }
        StartPosition = FormStartPosition.CenterScreen;
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Controls.Add(view);
        Shown += async delegate { await OpenReader(); };
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        if (!launcher) return;
        int dark = 1;  // DWMWA_USE_IMMERSIVE_DARK_MODE (20; 19 on early Windows 10 builds)
        try
        {
            if (DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int)) != 0)
                DwmSetWindowAttribute(Handle, 19, ref dark, sizeof(int));
        }
        catch (DllNotFoundException) { }
        catch (EntryPointNotFoundException) { }
    }

    // Launcher URLs may carry one opaque bootstrap code: /?launch=[A-Za-z0-9_-]{16,80}.
    private static bool LauncherQuery(string query)
    {
        if (query.Length == 0) return true;
        const string prefix = "?launch=";
        if (!query.StartsWith(prefix, StringComparison.Ordinal)) return false;
        int length = query.Length - prefix.Length;
        if (length < 16 || length > 80) return false;
        for (int i = prefix.Length; i < query.Length; ++i)
        {
            char c = query[i];
            if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_' || c == '-')) return false;
        }
        return true;
    }

    private bool IsLocal(Uri uri)
    {
        return uri.Scheme == "http" && uri.Host == "127.0.0.1" &&
            uri.Port == origin.Port && uri.UserInfo.Length == 0;
    }

    private void OpenLink(string value, bool clicked)
    {
        Uri link;
        if (!clicked || !Uri.TryCreate(value, UriKind.Absolute, out link)) return;
        if (IsLocal(link)) view.CoreWebView2.Navigate(link.AbsoluteUri);
        else if ((link.Scheme == "https" || link.Scheme == "http") && link.UserInfo.Length == 0)
        {
            try { Process.Start(new ProcessStartInfo(link.AbsoluteUri) { UseShellExecute = true }); }
            catch (System.ComponentModel.Win32Exception)
            {
                MessageBox.Show(this, "Windows could not open the link in your default browser.", Text);
            }
        }
    }

    private async Task OpenReader()
    {
        try
        {
            var engine = await CoreWebView2Environment.CreateAsync(null, profile);
            if (IsDisposed) return;
            await view.EnsureCoreWebView2Async(engine);
            if (IsDisposed) return;
            var core = view.CoreWebView2;
            core.Settings.IsWebMessageEnabled = false;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.AreDevToolsEnabled = false;
            if (!launcher)
                await core.AddScriptToExecuteOnDocumentCreatedAsync(
                    "if (window === window.top) window.nexusDesktopPhoneLink = true;");
            core.NavigationStarting += (sender, args) =>
            {
                Uri url;
                if (Uri.TryCreate(args.Uri, UriKind.Absolute, out url) && IsLocal(url))
                {
                    if (url.PathAndQuery != "/__nexus_connect_mobile") return;
                    args.Cancel = true;
                    if (!launcher && args.IsUserInitiated && !args.IsRedirected) BeginInvoke((Action)ConnectMobile);
                    return;
                }
                args.Cancel = true;
                if (args.IsUserInitiated && !args.IsRedirected) OpenLink(args.Uri, true);
            };
            core.NewWindowRequested += (sender, args) =>
            {
                args.Handled = true;
                OpenLink(args.Uri, args.IsUserInitiated);
            };
            core.PermissionRequested += (sender, args) => args.State = CoreWebView2PermissionState.Deny;
            if (smoke)
            {
                core.NavigationCompleted += async (sender, args) =>
                {
                    if (args.IsSuccess)
                    {
                        for (int i = 0; i < 50 && !IsDisposed; ++i)
                        {
                            var result = await core.ExecuteScriptAsync("!!document.querySelector('#root > *') && document.title.includes('NEXUS')");
                            if (result == "true") { outcome = 0; Close(); return; }
                            await Task.Delay(200);
                        }
                    }
                    outcome = 3;
                    Close();
                };
            }
            core.Navigate(origin.AbsoluteUri);
        }
        catch (Exception ex)
        {
            if (IsDisposed) return;
            outcome = 2;
            Console.Error.WriteLine(ex);
            if (!smoke) MessageBox.Show(this, "The reader could not start. Check that Microsoft Edge WebView2 Runtime is installed, then try again.", Text);
            Close();
        }
    }

    [STAThread]
    private static int Main(string[] args)
    {
        if (args.Length == 1 && args[0] == "--check-runtime")
        {
            try { return String.IsNullOrEmpty(CoreWebView2Environment.GetAvailableBrowserVersionString()) ? 2 : 0; }
            catch (Exception) { return 2; }
        }
        Uri url;
        bool smoke = args.Length == 3 && args[2] == "--smoke";
        bool launcher = args.Length == 3 && args[2] == "--launcher";
        if (args.Length < 2 || args.Length > 3 || (args.Length == 3 && !smoke && !launcher) ||
            !Uri.TryCreate(args[0], UriKind.Absolute, out url) || url.Scheme != "http" ||
            url.Host != "127.0.0.1" || url.Port < 1024 || url.UserInfo.Length != 0 || url.Fragment.Length != 0 ||
            (launcher ? url.AbsolutePath != "/" || !LauncherQuery(url.Query) : url.PathAndQuery != "/")) return 1;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        using (var window = new NexusDesktop(url, Path.GetFullPath(args[1]), smoke, launcher))
        {
            if (smoke) window.outcome = 3;
            Application.Run(window);
            return window.outcome;
        }
    }
}
