using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Net;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace Trae2APIHubTray
{
    internal static class Program
    {
        [STAThread]
        private static void Main(string[] args)
        {
            string hubDir = ResolveHubDir(args);
            int port = ResolvePort(args, 8791);

            bool createdNew;
            using (Mutex mutex = new Mutex(true, "Local\\Trae2APIHubTray_" + port, out createdNew))
            {
                if (!createdNew)
                {
                    return;
                }

                ServicePointManager.Expect100Continue = false;
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new TrayHostForm(hubDir, port));
            }
        }

        private static string ResolveHubDir(string[] args)
        {
            for (int i = 0; i < args.Length - 1; i++)
            {
                if (string.Equals(args[i], "--hub-dir", StringComparison.OrdinalIgnoreCase) &&
                    Directory.Exists(args[i + 1]))
                {
                    return Path.GetFullPath(args[i + 1]);
                }
            }

            string exeDir = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            DirectoryInfo parent = Directory.GetParent(exeDir);
            if (parent != null && File.Exists(Path.Combine(parent.FullName, "trae_proxy.py")))
            {
                return parent.FullName;
            }
            if (File.Exists(Path.Combine(exeDir, "trae_proxy.py")))
            {
                return exeDir;
            }
            return Environment.CurrentDirectory;
        }

        private static int ResolvePort(string[] args, int fallback)
        {
            for (int i = 0; i < args.Length - 1; i++)
            {
                int p;
                if (string.Equals(args[i], "--port", StringComparison.OrdinalIgnoreCase) &&
                    int.TryParse(args[i + 1], out p) && p > 0 && p <= 65535)
                {
                    return p;
                }
            }
            return fallback;
        }
    }

    internal sealed class TrayHostForm : Form
    {
        private const int WS_EX_NOACTIVATE = 0x08000000;
        private const int WS_EX_TOOLWINDOW = 0x00000080;
        private const int WM_POWERBROADCAST = 0x0218;
        private const int PBT_APMRESUMESUSPEND = 0x0007;
        private const int PBT_APMRESUMEAUTOMATIC = 0x0012;
        private const uint WM_NULL = 0x0000;

        [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern uint RegisterWindowMessage(string lpString);

        [DllImport("user32.dll")]
        private static extern bool SetForegroundWindow(IntPtr hWnd);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);

        private readonly uint _wmTaskbarCreated;
        private readonly string _hubDir;
        private readonly int _port;
        private readonly string _baseUrl;
        private readonly JavaScriptSerializer _json = new JavaScriptSerializer();

        private readonly NotifyIcon _notifyIcon;
        private readonly ContextMenuStrip _menu;
        private readonly ToolStripMenuItem _miStatus;
        private readonly ToolStripMenuItem _miCredits;
        private readonly ToolStripMenuItem _miOpenDashboard;
        private readonly ToolStripMenuItem _miStartOrRestart;
        private readonly ToolStripMenuItem _miRefreshCredits;
        private readonly ToolStripMenuItem _miRefreshModels;
        private readonly ToolStripMenuItem _miLaunchBridge;
        private readonly ToolStripMenuItem _miOpenDemo;
        private readonly ToolStripMenuItem _miOpenRoot;
        private readonly ToolStripMenuItem _miAutoStart;
        private readonly ToolStripMenuItem _miStopProxy;
        private readonly ToolStripMenuItem _miExitAll;

        private readonly System.Windows.Forms.Timer _pollTimer;
        private readonly System.Windows.Forms.Timer _reregister5s;
        private readonly System.Windows.Forms.Timer _reregister15s;

        private Icon _iconGreen;
        private Icon _iconAmber;
        private Icon _iconRed;
        private Icon _currentIcon;

        private volatile bool _isRunning;
        private volatile int _accountsReady;
        private volatile int _accountsTotal;
        private string _version = "1.13.9";
        private string _realm = "cn";
        private string _creditsText = "--";
        private int _pollBusy = 0;

        public TrayHostForm(string hubDir, int port)
        {
            _hubDir = hubDir;
            _port = port;
            _baseUrl = "http://127.0.0.1:" + port;
            _wmTaskbarCreated = RegisterWindowMessage("TaskbarCreated");

            // Force handle creation on top-level unparented message sink
            IntPtr h = this.Handle;

            _iconGreen = CreateStatusIcon(Color.FromArgb(22, 163, 74));
            _iconAmber = CreateStatusIcon(Color.FromArgb(217, 119, 6));
            _iconRed = CreateStatusIcon(Color.FromArgb(220, 38, 38));

            _miStatus = new ToolStripMenuItem("状态: 正在探测...") { Enabled = false };
            _miCredits = new ToolStripMenuItem("积分: --") { Enabled = false };

            _miOpenDashboard = new ToolStripMenuItem("打开看板 (Dashboard)", null, OnOpenDashboard);
            _miOpenDashboard.Font = new Font(_miOpenDashboard.Font, FontStyle.Bold);

            _miStartOrRestart = new ToolStripMenuItem("启动网关服务", null, OnStartOrRestart);
            _miRefreshCredits = new ToolStripMenuItem("刷新积分 (校准)", null, OnRefreshCredits);
            _miRefreshModels = new ToolStripMenuItem("刷新模型池 (同步 Codex)", null, OnRefreshModels);
            _miLaunchBridge = new ToolStripMenuItem("启动 Trae CN 桥接 (9335 · demo)", null, OnLaunchTraeBridge);
            _miOpenDemo = new ToolStripMenuItem("打开 demo 挂靠目录", null, OnOpenDemoDir);
            _miOpenRoot = new ToolStripMenuItem("打开工具根目录", null, OnOpenRootDir);
            _miAutoStart = new ToolStripMenuItem("开机自启动", null, OnToggleAutoStart);
            _miStopProxy = new ToolStripMenuItem("仅停止网关服务", null, OnStopProxyOnly);
            _miExitAll = new ToolStripMenuItem("退出 (停止服务并退出托盘)", null, OnExitAll);

            _menu = new ContextMenuStrip();
            _menu.Items.AddRange(new ToolStripItem[]
            {
                _miStatus,
                _miCredits,
                new ToolStripSeparator(),
                _miOpenDashboard,
                _miStartOrRestart,
                _miRefreshCredits,
                _miRefreshModels,
                _miLaunchBridge,
                new ToolStripSeparator(),
                _miOpenDemo,
                _miOpenRoot,
                _miAutoStart,
                new ToolStripSeparator(),
                _miStopProxy,
                _miExitAll
            });
            _menu.Opening += OnMenuOpening;

            _currentIcon = _iconAmber;
            _notifyIcon = new NotifyIcon
            {
                Icon = _currentIcon,
                Text = "Trae2API-Hub (初始化...)",
                ContextMenuStrip = null,
                Visible = true
            };
            _notifyIcon.MouseUp += OnNotifyIconMouseUp;
            _notifyIcon.DoubleClick += OnOpenDashboard;

            _pollTimer = new System.Windows.Forms.Timer { Interval = 8000 };
            _pollTimer.Tick += (s, e) => RefreshStatusAsync();
            _pollTimer.Start();

            _reregister5s = new System.Windows.Forms.Timer { Interval = 5000 };
            _reregister5s.Tick += (s, e) =>
            {
                _reregister5s.Stop();
                ForceReregisterIcon();
            };
            _reregister5s.Start();

            _reregister15s = new System.Windows.Forms.Timer { Interval = 15000 };
            _reregister15s.Tick += (s, e) =>
            {
                _reregister15s.Stop();
                ForceReregisterIcon();
            };
            _reregister15s.Start();

            RefreshStatusAsync();
        }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.Parent = IntPtr.Zero;
                cp.ExStyle |= (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE);
                return cp;
            }
        }

        protected override void SetVisibleCore(bool value)
        {
            base.SetVisibleCore(false);
        }

        protected override void WndProc(ref Message m)
        {
            if (_wmTaskbarCreated != 0 && (uint)m.Msg == _wmTaskbarCreated)
            {
                ForceReregisterIcon();
            }
            else if (m.Msg == WM_POWERBROADCAST)
            {
                int wp = m.WParam.ToInt32();
                if (wp == PBT_APMRESUMEAUTOMATIC || wp == PBT_APMRESUMESUSPEND)
                {
                    ForceReregisterIcon();
                    RefreshStatusAsync();
                }
            }
            base.WndProc(ref m);
        }

        private void ForceReregisterIcon()
        {
            try
            {
                _notifyIcon.Visible = false;
                _notifyIcon.Visible = true;
            }
            catch
            {
            }
        }

        private void OnNotifyIconMouseUp(object sender, MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Right)
            {
                try
                {
                    SetForegroundWindow(this.Handle);
                    _miAutoStart.Checked = File.Exists(GetStartupShortcutPath());
                    UpdateUiLabels();
                    RefreshStatusAsync();
                    _menu.Show(Cursor.Position);
                    PostMessage(this.Handle, WM_NULL, IntPtr.Zero, IntPtr.Zero);
                }
                catch
                {
                }
            }
        }

        private void OnMenuOpening(object sender, EventArgs e)
        {
            _miAutoStart.Checked = File.Exists(GetStartupShortcutPath());
            UpdateUiLabels();
            RefreshStatusAsync();
        }

        private void RefreshStatusAsync()
        {
            if (Interlocked.CompareExchange(ref _pollBusy, 1, 0) != 0)
            {
                return;
            }

            ThreadPool.QueueUserWorkItem(_ =>
            {
                bool running = false;
                int ready = 0;
                int total = 0;
                string ver = _version;
                string realm = _realm;
                string credits = "--";

                try
                {
                    string healthRaw = HttpRequest("GET", _baseUrl + "/health", null, 1200);
                    Dictionary<string, object> health = _json.Deserialize<Dictionary<string, object>>(healthRaw);
                    if (health != null && health.ContainsKey("ok") && Convert.ToBoolean(health["ok"]))
                    {
                        running = true;
                        if (health.ContainsKey("version") && health["version"] != null)
                            ver = Convert.ToString(health["version"]);
                        if (health.ContainsKey("realm") && health["realm"] != null)
                            realm = Convert.ToString(health["realm"]);
                        if (health.ContainsKey("accounts_ready"))
                            ready = Convert.ToInt32(health["accounts_ready"]);
                        if (health.ContainsKey("accounts"))
                            total = Convert.ToInt32(health["accounts"]);
                    }
                }
                catch
                {
                    running = false;
                }

                if (running)
                {
                    try
                    {
                        string credRaw = HttpRequest("GET", _baseUrl + "/credits/summary", null, 1500);
                        Dictionary<string, object> credObj = _json.Deserialize<Dictionary<string, object>>(credRaw);
                        if (credObj != null && credObj.ContainsKey("totals"))
                        {
                            Dictionary<string, object> totals = credObj["totals"] as Dictionary<string, object>;
                            if (totals != null && totals.ContainsKey("remain") && totals["remain"] != null)
                            {
                                double rem = Convert.ToDouble(totals["remain"]);
                                credits = rem.ToString("0.##");
                            }
                        }
                    }
                    catch
                    {
                    }
                }

                try
                {
                    if (!IsDisposed)
                    {
                        BeginInvoke((Action)(() =>
                        {
                            _isRunning = running;
                            _accountsReady = ready;
                            _accountsTotal = total;
                            _version = ver;
                            _realm = realm;
                            _creditsText = credits;
                            UpdateUiLabels();
                        }));
                    }
                }
                catch
                {
                }
                finally
                {
                    Interlocked.Exchange(ref _pollBusy, 0);
                }
            });
        }

        private void UpdateUiLabels()
        {
            Icon targetIcon;
            string tip;

            if (!_isRunning)
            {
                targetIcon = _iconRed;
                _miStatus.Text = "状态: 未运行 (端口 " + _port + ")";
                _miCredits.Text = "积分: 服务未启动";
                _miStartOrRestart.Text = "启动网关服务";
                _miRefreshCredits.Enabled = false;
                _miRefreshModels.Enabled = false;
                _miStopProxy.Enabled = false;
                tip = "Trae2API-Hub | 未运行 (双击启动并打开看板)";
            }
            else if (_accountsReady <= 0)
            {
                targetIcon = _iconAmber;
                _miStatus.Text = string.Format("状态: 运行中 v{0} ({1} · {2}/{3} 可用)", _version, _realm, _accountsReady, _accountsTotal);
                _miCredits.Text = "积分: 剩余 " + _creditsText;
                _miStartOrRestart.Text = "重启网关服务";
                _miRefreshCredits.Enabled = true;
                _miRefreshModels.Enabled = true;
                _miStopProxy.Enabled = true;
                tip = string.Format("Trae2API-Hub v{0} | 无可用账号 ({1}/{2})", _version, _accountsReady, _accountsTotal);
            }
            else
            {
                targetIcon = _iconGreen;
                _miStatus.Text = string.Format("状态: 运行中 v{0} ({1} · {2}/{3} 可用)", _version, _realm, _accountsReady, _accountsTotal);
                _miCredits.Text = "积分: 剩余 " + _creditsText;
                _miStartOrRestart.Text = "重启网关服务";
                _miRefreshCredits.Enabled = true;
                _miRefreshModels.Enabled = true;
                _miStopProxy.Enabled = true;
                tip = string.Format("Trae2API-Hub v{0} | {1}/{2} 账号 | 余 {3} 积分", _version, _accountsReady, _accountsTotal, _creditsText);
            }

            if (!ReferenceEquals(_currentIcon, targetIcon))
            {
                _currentIcon = targetIcon;
                _notifyIcon.Icon = _currentIcon;
            }
            _notifyIcon.Text = TruncateTooltip(tip, 63);
        }

        private void OnOpenDashboard(object sender, EventArgs e)
        {
            try
            {
                string guiVbs = Path.Combine(_hubDir, "launch-gui.vbs");
                if (File.Exists(guiVbs))
                {
                    StartHidden("wscript.exe", "\"" + guiVbs + "\"", _hubDir);
                }
                else
                {
                    Process.Start(new ProcessStartInfo(_baseUrl + "/") { UseShellExecute = true });
                }
            }
            catch (Exception ex)
            {
                ShowBalloon("打开看板失败", ex.Message, ToolTipIcon.Error);
            }
        }

        private void OnStartOrRestart(object sender, EventArgs e)
        {
            bool wasRunning = _isRunning;
            ThreadPool.QueueUserWorkItem(_ =>
            {
                if (wasRunning)
                {
                    RunStopScript(keepTray: true);
                    Thread.Sleep(500);
                }
                StartProxyProcess();
                for (int i = 0; i < 16; i++)
                {
                    Thread.Sleep(300);
                    try
                    {
                        string raw = HttpRequest("GET", _baseUrl + "/health", null, 800);
                        if (raw.Contains("trae2api-hub"))
                        {
                            RefreshStatusAsync();
                            ShowBalloon("Trae2API-Hub", wasRunning ? "网关服务已重启。" : "网关服务已启动。", ToolTipIcon.Info);
                            return;
                        }
                    }
                    catch
                    {
                    }
                }
                RefreshStatusAsync();
                ShowBalloon("Trae2API-Hub", "网关启动超时，请检查日志。", ToolTipIcon.Warning);
            });
        }

        private void OnRefreshCredits(object sender, EventArgs e)
        {
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string raw = HttpRequest("GET", _baseUrl + "/accounts/credits", null, 12000);
                    Dictionary<string, object> res = _json.Deserialize<Dictionary<string, object>>(raw);
                    int count = (res != null && res.ContainsKey("refreshed")) ? Convert.ToInt32(res["refreshed"]) : 0;
                    RefreshStatusAsync();
                    ShowBalloon("积分校准完成", "已校准 " + count + " 个可用账号的最新积分。", ToolTipIcon.Info);
                }
                catch (Exception ex)
                {
                    ShowBalloon("积分校准失败", ex.Message, ToolTipIcon.Error);
                }
            });
        }

        private void OnRefreshModels(object sender, EventArgs e)
        {
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string raw = HttpRequest("POST", _baseUrl + "/models/refresh", "{\"sync_codex\":true}", 15000);
                    Dictionary<string, object> res = _json.Deserialize<Dictionary<string, object>>(raw);
                    int added = (res != null && res.ContainsKey("added_solo_models")) ? Convert.ToInt32(res["added_solo_models"]) : 0;
                    bool syncedCodex = res != null && res.ContainsKey("codex_catalog") && res["codex_catalog"] != null;
                    string msg = syncedCodex
                        ? ("模型目录已刷新（新增 " + added + " 个 SOLO 模型），并已同步 Codex Catalog。")
                        : ("模型目录已刷新（新增 " + added + " 个 SOLO 模型），Codex Catalog 无需变更。");
                    ShowBalloon("模型池已更新", msg, ToolTipIcon.Info);
                }
                catch (Exception ex)
                {
                    ShowBalloon("模型池同步失败", ex.Message, ToolTipIcon.Error);
                }
            });
        }

        private void OnOpenDemoDir(object sender, EventArgs e)
        {
            string demoDir = Path.GetFullPath(Path.Combine(_hubDir, "..", "demo"));
            if (!Directory.Exists(demoDir))
            {
                Directory.CreateDirectory(demoDir);
            }
            Process.Start(new ProcessStartInfo("explorer.exe", "\"" + demoDir + "\"") { UseShellExecute = true });
        }

        private void OnLaunchTraeBridge(object sender, EventArgs e)
        {
            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    string check = HttpRequest("GET", "http://127.0.0.1:9335/json/list", null, 800);
                    if (!string.IsNullOrEmpty(check))
                    {
                        ShowBalloon("Trae CN 9335 桥接", "9335 调试桥接已在线，无需重复启动。", ToolTipIcon.Info);
                        return;
                    }
                }
                catch
                {
                }

                Process[] existing = Process.GetProcessesByName("Trae CN");
                if (existing != null && existing.Length > 0)
                {
                    ShowBalloon("需重启 Trae CN", "检测到普通 Trae CN 正在运行，请先关闭它后再点击此项以开启 9335 调试桥接。", ToolTipIcon.Warning);
                    return;
                }

                string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string traeExe = Path.Combine(localApp, "Programs", "Trae CN", "Trae CN.exe");
                if (!File.Exists(traeExe))
                {
                    ShowBalloon("未找到 Trae CN", "请确认已安装 Trae CN 客户端。", ToolTipIcon.Error);
                    return;
                }
                string demoDir = Path.GetFullPath(Path.Combine(_hubDir, "..", "demo"));
                if (!Directory.Exists(demoDir))
                {
                    Directory.CreateDirectory(demoDir);
                }
                Process.Start(new ProcessStartInfo
                {
                    FileName = traeExe,
                    Arguments = "--remote-debugging-port=9335 --remote-allow-origins=* \"" + demoDir + "\"",
                    WorkingDirectory = demoDir,
                    UseShellExecute = true
                });
                ShowBalloon("Trae CN 9335 桥接", "已拉起调试版 Trae CN (demo)，就绪后即可使用 ahaIpc / Kuka-T。", ToolTipIcon.Info);
            });
        }

        private void OnOpenRootDir(object sender, EventArgs e)
        {
            Process.Start(new ProcessStartInfo("explorer.exe", "\"" + _hubDir + "\"") { UseShellExecute = true });
        }

        private void OnToggleAutoStart(object sender, EventArgs e)
        {
            string lnk = GetStartupShortcutPath();
            if (File.Exists(lnk))
            {
                try
                {
                    File.Delete(lnk);
                    _miAutoStart.Checked = false;
                    ShowBalloon("开机自启动", "已关闭开机自启动。", ToolTipIcon.Info);
                }
                catch (Exception ex)
                {
                    ShowBalloon("操作失败", ex.Message, ToolTipIcon.Error);
                }
            }
            else
            {
                try
                {
                    string silentVbs = Path.Combine(_hubDir, "launch-silent.vbs");
                    CreateShortcut(lnk, "wscript.exe", "\"" + silentVbs + "\"", _hubDir, "Trae2API-Hub 静默后台与托盘");
                    _miAutoStart.Checked = true;
                    ShowBalloon("开机自启动", "已开启开机自启动（无黑框静默模式）。", ToolTipIcon.Info);
                }
                catch (Exception ex)
                {
                    ShowBalloon("操作失败", ex.Message, ToolTipIcon.Error);
                }
            }
        }

        private void OnStopProxyOnly(object sender, EventArgs e)
        {
            ThreadPool.QueueUserWorkItem(_ =>
            {
                RunStopScript(keepTray: true);
                Thread.Sleep(400);
                RefreshStatusAsync();
                ShowBalloon("Trae2API-Hub", "后台网关服务已停止，托盘保持常驻。", ToolTipIcon.Info);
            });
        }

        private void OnExitAll(object sender, EventArgs e)
        {
            _pollTimer.Stop();
            _notifyIcon.Visible = false;
            RunStopScript(keepTray: true);
            Application.ExitThread();
        }

        private void StartProxyProcess()
        {
            string pyExe = FindPythonExe(_hubDir);
            string proxyScript = Path.Combine(_hubDir, "trae_proxy.py");
            string args = pyExe.EndsWith("py.exe", StringComparison.OrdinalIgnoreCase) || pyExe == "py"
                ? "-3 -u -X faulthandler \"" + proxyScript + "\" --port " + _port
                : "-u -X faulthandler \"" + proxyScript + "\" --port " + _port;

            ProcessStartInfo psi = new ProcessStartInfo
            {
                FileName = pyExe,
                Arguments = args,
                WorkingDirectory = _hubDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
            if (string.IsNullOrEmpty(psi.EnvironmentVariables["TRAE_BRIDGE_MODE"]))
                psi.EnvironmentVariables["TRAE_BRIDGE_MODE"] = "auto";
            if (string.IsNullOrEmpty(psi.EnvironmentVariables["TRAE_BRIDGE_PROJECT"]))
                psi.EnvironmentVariables["TRAE_BRIDGE_PROJECT"] = "demo";

            Process.Start(psi);
        }

        private void RunStopScript(bool keepTray)
        {
            string stopPs1 = Path.Combine(_hubDir, "stop-trae2api-hub.ps1");
            if (!File.Exists(stopPs1))
            {
                return;
            }
            string args = "-NoProfile -ExecutionPolicy Bypass -File \"" + stopPs1 + "\"" + (keepTray ? " -KeepTray" : "");
            ProcessStartInfo psi = new ProcessStartInfo
            {
                FileName = "powershell.exe",
                Arguments = args,
                WorkingDirectory = _hubDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            };
            using (Process p = Process.Start(psi))
            {
                if (p != null)
                {
                    p.WaitForExit(5000);
                }
            }
        }

        private static string FindPythonExe(string hubDir)
        {
            string localPy = Path.Combine(hubDir, "python", "python.exe");
            if (File.Exists(localPy)) return localPy;

            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string[] vers = { "Python313", "Python312", "Python311", "Python310" };
            foreach (string v in vers)
            {
                string cand = Path.Combine(localApp, "Programs", "Python", v, "python.exe");
                if (File.Exists(cand)) return cand;
            }
            return "py.exe";
        }

        private static void StartHidden(string fileName, string arguments, string workDir)
        {
            Process.Start(new ProcessStartInfo
            {
                FileName = fileName,
                Arguments = arguments,
                WorkingDirectory = workDir,
                UseShellExecute = false,
                CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            });
        }

        private static string GetStartupShortcutPath()
        {
            string startup = Environment.GetFolderPath(Environment.SpecialFolder.Startup);
            return Path.Combine(startup, "Trae2API-Hub.lnk");
        }

        private static void CreateShortcut(string shortcutPath, string targetPath, string arguments, string workDir, string description)
        {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell");
            object shell = Activator.CreateInstance(shellType);
            try
            {
                object sc = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { shortcutPath });
                Type scType = sc.GetType();
                scType.InvokeMember("TargetPath", BindingFlags.SetProperty, null, sc, new object[] { targetPath });
                scType.InvokeMember("Arguments", BindingFlags.SetProperty, null, sc, new object[] { arguments });
                scType.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, sc, new object[] { workDir });
                scType.InvokeMember("Description", BindingFlags.SetProperty, null, sc, new object[] { description });
                scType.InvokeMember("WindowStyle", BindingFlags.SetProperty, null, sc, new object[] { 7 });
                scType.InvokeMember("Save", BindingFlags.InvokeMethod, null, sc, null);
                Marshal.FinalReleaseComObject(sc);
            }
            finally
            {
                Marshal.FinalReleaseComObject(shell);
            }
        }

        private string ReadTrayToken()
        {
            try
            {
                string tokPath = Path.Combine(_hubDir, "data", ".tray-token");
                if (File.Exists(tokPath))
                {
                    return File.ReadAllText(tokPath, Encoding.UTF8).Trim();
                }
            }
            catch
            {
            }
            return string.Empty;
        }

        private string HttpRequest(string method, string url, string body, int timeoutMs)
        {
            HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
            req.Method = method;
            req.Timeout = timeoutMs;
            req.ReadWriteTimeout = timeoutMs;
            if (url.StartsWith(_baseUrl, StringComparison.OrdinalIgnoreCase))
            {
                string trayTok = ReadTrayToken();
                if (!string.IsNullOrEmpty(trayTok))
                {
                    req.Headers["X-Tray-Token"] = trayTok;
                }
            }
            if (!string.IsNullOrEmpty(body))
            {
                byte[] bytes = Encoding.UTF8.GetBytes(body);
                req.ContentType = "application/json; charset=utf-8";
                req.ContentLength = bytes.Length;
                using (Stream reqStream = req.GetRequestStream())
                {
                    reqStream.Write(bytes, 0, bytes.Length);
                }
            }
            using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
            using (StreamReader reader = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
            {
                return reader.ReadToEnd();
            }
        }

        private void ShowBalloon(string title, string text, ToolTipIcon icon)
        {
            try
            {
                if (!IsDisposed)
                {
                    BeginInvoke((Action)(() =>
                    {
                        _notifyIcon.ShowBalloonTip(2500, title, text, icon);
                    }));
                }
            }
            catch
            {
            }
        }

        private static string TruncateTooltip(string text, int maxLen)
        {
            if (string.IsNullOrEmpty(text) || text.Length <= maxLen) return text;
            return text.Substring(0, maxLen - 3) + "...";
        }

        private static Icon CreateStatusIcon(Color dotColor)
        {
            using (Bitmap bmp = new Bitmap(32, 32))
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.Clear(Color.Transparent);

                using (SolidBrush bg = new SolidBrush(Color.FromArgb(24, 24, 27)))
                {
                    g.FillEllipse(bg, 2, 2, 28, 28);
                }
                using (Pen border = new Pen(dotColor, 2.5f))
                {
                    g.DrawEllipse(border, 2, 2, 28, 28);
                }
                using (Font f = new Font("Segoe UI", 13f, FontStyle.Bold, GraphicsUnit.Pixel))
                using (SolidBrush fg = new SolidBrush(Color.White))
                {
                    StringFormat sf = new StringFormat
                    {
                        Alignment = StringAlignment.Center,
                        LineAlignment = StringAlignment.Center
                    };
                    g.DrawString("T", f, fg, new RectangleF(1, 2, 28, 28), sf);
                }
                using (SolidBrush dot = new SolidBrush(dotColor))
                {
                    g.FillEllipse(dot, 20, 20, 10, 10);
                }

                IntPtr hIcon = bmp.GetHicon();
                try
                {
                    using (Icon temp = Icon.FromHandle(hIcon))
                    {
                        return (Icon)temp.Clone();
                    }
                }
                finally
                {
                    DestroyIcon(hIcon);
                }
            }
        }

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool DestroyIcon(IntPtr hIcon);

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                if (_pollTimer != null) _pollTimer.Dispose();
                if (_reregister5s != null) _reregister5s.Dispose();
                if (_reregister15s != null) _reregister15s.Dispose();
                if (_notifyIcon != null) _notifyIcon.Dispose();
                if (_menu != null) _menu.Dispose();
                if (_iconGreen != null) _iconGreen.Dispose();
                if (_iconAmber != null) _iconAmber.Dispose();
                if (_iconRed != null) _iconRed.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
