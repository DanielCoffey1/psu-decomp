using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Security.Authentication;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace PsuOnline {
    public sealed class ConnectionProfile {
        public int version { get; set; }
        public string server { get; set; }
        public int port { get; set; }
        public string token { get; set; }
        public string certificate_sha256 { get; set; }
        public static ConnectionProfile Load(string path) {
            if (new FileInfo(path).Length > 16384) throw new InvalidDataException("This invitation is too large.");
            var p = new JavaScriptSerializer().Deserialize<ConnectionProfile>(File.ReadAllText(path));
            if (p == null || p.version != 1 || String.IsNullOrEmpty(p.server) || p.server.Length > 253 ||
                Uri.CheckHostName(p.server) == UriHostNameType.Unknown || p.port < 1 || p.port > 65535 ||
                !Hex(p.token) || !Hex(p.certificate_sha256))
                throw new InvalidDataException("This is not a valid PSU player invitation.");
            return p;
        }
        static bool Hex(string value) { return value != null && Regex.IsMatch(value, @"\A[0-9a-fA-F]{64}\z"); }
        public static byte[] Bytes(string value) { return Enumerable.Range(0, value.Length / 2).Select(i => Convert.ToByte(value.Substring(i * 2, 2), 16)).ToArray(); }
        public string Json() { return new JavaScriptSerializer().Serialize(this); }
        public string Identity() { using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(Bytes(token))).Replace("-", "").Substring(0, 16); }
    }

    // Each native connection has its own pinned, authenticated TLS connection.
    public sealed class Bridge : IDisposable {
        readonly ConnectionProfile profile;
        readonly TcpListener listener = new TcpListener(IPAddress.Loopback, 0);
        readonly ConcurrentDictionary<int, TcpClient> active = new ConcurrentDictionary<int, TcpClient>();
        readonly SemaphoreSlim slots = new SemaphoreSlim(8);
        int serial;
        volatile bool stopped;
        public int Port { get { return ((IPEndPoint)listener.LocalEndpoint).Port; } }
        public Bridge(ConnectionProfile value) { profile = value; }
        async Task<SslStream> Upstream(TcpClient remote) {
            Task connect = remote.ConnectAsync(profile.server, profile.port);
            if (await Task.WhenAny(connect, Task.Delay(10000)) != connect) throw new IOException("The server did not respond. Check your internet connection.");
            await connect;
            var secure = new SslStream(remote.GetStream(), false, (sender, cert, chain, errors) => {
                if (cert == null) return false;
                using (var sha = SHA256.Create()) {
                    var actual = sha.ComputeHash(cert.GetRawCertData());
                    var expected = ConnectionProfile.Bytes(profile.certificate_sha256);
                    int difference = 0; for (int i = 0; i < actual.Length; i++) difference |= actual[i] ^ expected[i];
                    return difference == 0;
                }
            });
            try {
                Task auth = secure.AuthenticateAsClientAsync(profile.server, null, SslProtocols.Tls12, false);
                if (await Task.WhenAny(auth, Task.Delay(10000)) != auth) throw new IOException("Server security handshake timed out.");
                await auth;
                var hello = Encoding.ASCII.GetBytes("PSUNET1\n").Concat(ConnectionProfile.Bytes(profile.token)).ToArray();
                await secure.WriteAsync(hello, 0, hello.Length);
                Task<byte[]> accepted = ReadExact(secure, 7);
                if (await Task.WhenAny(accepted, Task.Delay(10000)) != accepted) throw new IOException("The server did not accept this invitation in time.");
                if (Encoding.ASCII.GetString(await accepted) != "PSUOK1\n") throw new IOException("The server rejected this invitation.");
                return secure;
            } catch { secure.Dispose(); throw; }
        }
        public static async Task<byte[]> ReadExact(Stream stream, int length) {
            var bytes = new byte[length]; int offset = 0;
            while (offset < length) { int n = await stream.ReadAsync(bytes, offset, length - offset); if (n == 0) throw new IOException("The server closed the connection."); offset += n; }
            return bytes;
        }
        public async Task Check() {
            using (var socket = new TcpClient()) using (var secure = await Upstream(socket)) {
                var pending = ReadExact(secure, 176);
                if (await Task.WhenAny(pending, Task.Delay(10000)) != pending) throw new IOException("The game server did not answer.");
                var greeting = await pending;
                if (BitConverter.ToUInt32(greeting, 0) != 176 || greeting[4] != 2 || greeting[5] != 2)
                    throw new IOException("Unexpected game server response.");
            }
        }
        public async Task Start() { await Check(); listener.Start(); Accept(); }
        async void Accept() {
            try {
                while (!stopped) {
                    var local = await listener.AcceptTcpClientAsync();
                    if (!slots.Wait(0)) { local.Close(); continue; }
                    Handle(local);
                }
            } catch (ObjectDisposedException) {} catch (SocketException) { Dispose(); }
        }
        async void Handle(TcpClient local) {
            int a = Interlocked.Increment(ref serial), b = Interlocked.Increment(ref serial);
            var remote = new TcpClient(); active[a] = local; active[b] = remote;
            try {
                using (local) using (remote) using (var secure = await Upstream(remote)) {
                    Task send = Copy(local.GetStream(), secure), receive = Copy(secure, local.GetStream());
                    await Task.WhenAny(send, receive);
                    local.Close(); remote.Close();
                    try { await Task.WhenAll(send, receive); } catch (Exception) {}
                }
            } catch (IOException) {} catch (SocketException) {} catch (AuthenticationException) {} catch (ObjectDisposedException) {}
            finally { local.Close(); remote.Close(); TcpClient ignored; active.TryRemove(a, out ignored); active.TryRemove(b, out ignored); slots.Release(); }
        }
        static async Task Copy(Stream from, Stream to) { var buffer = new byte[32768]; int n; while ((n = await from.ReadAsync(buffer, 0, buffer.Length)) != 0) await to.WriteAsync(buffer, 0, n); }
        public void Dispose() { stopped = true; listener.Stop(); foreach (var socket in active.Values) socket.Close(); }
    }

    public sealed class OnlineForm : Form {
        readonly string root = AppDomain.CurrentDomain.BaseDirectory;
        readonly string storage = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PSU Community");
        readonly TextBox folder = new TextBox { Dock = DockStyle.Fill };
        readonly Label invitation = new Label { AutoSize = true };
        readonly Label status = new Label { AutoSize = true, MaximumSize = new Size(620, 0) };
        readonly Button play = new Button { Text = "Play online", AutoSize = true };
        readonly Button import = new Button { Text = "Import invitation...", AutoSize = true };
        readonly Button browse = new Button { Text = "Choose folder...", AutoSize = true };
        readonly CheckBox controller = new CheckBox { Text = "Use a controller", AutoSize = true };
        ConnectionProfile profile;
        Bridge bridge;
        Process game;
        bool busy;
        string ProfilePath { get { return Path.Combine(storage, "connection.json"); } }
        public OnlineForm() {
            Text = "PSU Community — Play online"; Font = new Font("Segoe UI", 10);
            AutoScaleMode = AutoScaleMode.Dpi; AutoScaleDimensions = new SizeF(96, 96);
            ClientSize = new Size(720, 470); MinimumSize = new Size(650, 470); StartPosition = FormStartPosition.CenterScreen;
            BackColor = Color.FromArgb(247, 249, 252);
            var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(26), ColumnCount = 2, AutoScroll = true };
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100)); layout.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize)); Controls.Add(layout);
            Action<Control, int> wide = (control, height) => { int row = layout.RowCount++; layout.RowStyles.Add(new RowStyle(SizeType.Absolute, height)); layout.Controls.Add(control, 0, row); layout.SetColumnSpan(control, 2); };
            wide(new Label { Text = "PHANTASY STAR UNIVERSE", Font = new Font("Segoe UI", 20, FontStyle.Bold), ForeColor = Color.FromArgb(22, 48, 78), AutoSize = true }, 50);
            wide(new Label { Text = "Community online play", AutoSize = true }, 34);
            wide(new Label { Text = "1. Import your private player invitation.", AutoSize = true }, 30);
            wide(import, 40); wide(invitation, 30);
            wide(new Label { Text = "2. Choose your extracted game folder (contains default.xex and DATA).", AutoSize = true }, 32);
            int pathRow = layout.RowCount++; layout.RowStyles.Add(new RowStyle(SizeType.Absolute, 42)); layout.Controls.Add(folder, 0, pathRow); layout.Controls.Add(browse, 1, pathRow);
            wide(controller, 30); wide(play, 42);
            wide(new Label { Text = "Then select Xbox Live in the game. Your choices are remembered.", AutoSize = true }, 32);
            wide(status, 65);
            Directory.CreateDirectory(storage);
            var acl = Directory.GetAccessControl(storage);
            acl.SetAccessRuleProtection(true, false);
            acl.AddAccessRule(new System.Security.AccessControl.FileSystemAccessRule(System.Security.Principal.WindowsIdentity.GetCurrent().User,
                System.Security.AccessControl.FileSystemRights.FullControl, System.Security.AccessControl.InheritanceFlags.ContainerInherit | System.Security.AccessControl.InheritanceFlags.ObjectInherit,
                System.Security.AccessControl.PropagationFlags.None, System.Security.AccessControl.AccessControlType.Allow));
            Directory.SetAccessControl(storage, acl);
            if (File.Exists(Path.Combine(storage, "game-folder.txt"))) folder.Text = File.ReadAllText(Path.Combine(storage, "game-folder.txt"));
            controller.Checked = File.Exists(Path.Combine(storage, "controller.txt"));
            try {
                if (File.Exists(Path.Combine(root, "player.psu-profile.json"))) Import(Path.Combine(root, "player.psu-profile.json"));
                else if (File.Exists(ProfilePath)) profile = ConnectionProfile.Load(ProfilePath);
            } catch (Exception) { status.Text = "Please import a valid player invitation."; }
            RefreshProfile();
            import.Click += (s, e) => { using (var dialog = new OpenFileDialog { Filter = "PSU player invitation (*.json)|*.json" }) if (dialog.ShowDialog(this) == DialogResult.OK) { try { Import(dialog.FileName); } catch (Exception ex) { status.Text = ex.Message; } } };
            browse.Click += (s, e) => { using (var dialog = new OpenFileDialog { Title = "Choose default.xex in your extracted game folder", Filter = "Xbox game executable (default.xex)|default.xex", InitialDirectory = folder.Text }) if (dialog.ShowDialog(this) == DialogResult.OK) {
                folder.Text = Path.GetDirectoryName(dialog.FileName);
            } };
            play.Click += async (s, e) => await Play();
            FormClosing += (s, e) => { if (busy) { e.Cancel = true; status.Text = "Close the game first; this window keeps it connected."; } else if (bridge != null) bridge.Dispose(); };
        }
        void Import(string path) {
            var value = ConnectionProfile.Load(path);
            string temporary = ProfilePath + ".tmp"; File.WriteAllText(temporary, value.Json(), new UTF8Encoding(false));
            if (File.Exists(ProfilePath)) File.Replace(temporary, ProfilePath, null); else File.Move(temporary, ProfilePath);
            profile = value; RefreshProfile(); status.Text = "Invitation saved. Keep the invitation private—it signs in as your player.";
        }
        void RefreshProfile() { invitation.Text = profile == null ? "No invitation imported yet." : "Ready to connect to " + profile.server; }
        async Task Play() {
            busy = true; play.Enabled = import.Enabled = browse.Enabled = controller.Enabled = false;
            try {
                if (profile == null) throw new InvalidOperationException("Import your player invitation first.");
                string data = folder.Text, executable = Path.Combine(root, "bin", "psu.exe");
                if (!File.Exists(executable) || !File.Exists(Path.Combine(root, "bin", "rexgpu-psu.dll"))) throw new IOException("Extract the complete online package before starting.");
                if (!File.Exists(Path.Combine(data, "default.xex")) || !Directory.Exists(Path.Combine(data, "DATA"))) throw new IOException("Choose the folder containing default.xex and DATA.");
                status.Text = "Checking your game and connecting...";
                string hash = await Task.Run(() => { using (var input = File.OpenRead(Path.Combine(data, "default.xex"))) using (var sha = SHA256.Create()) return BitConverter.ToString(sha.ComputeHash(input)).Replace("-", "").ToLowerInvariant(); });
                if (hash != "93d208ee55cc89265fbc6b9e95b1cf34ae364e47df713cd9f3e8adf6101c825e") throw new IOException("This game executable is not the supported Xbox 360 version.");
                bridge = new Bridge(profile); await bridge.Start();
                File.WriteAllText(Path.Combine(storage, "game-folder.txt"), data);
                if (controller.Checked) File.WriteAllText(Path.Combine(storage, "controller.txt"), "controller"); else File.Delete(Path.Combine(storage, "controller.txt"));
                string runtime = Path.Combine(storage, "players", profile.Identity()); Directory.CreateDirectory(runtime);
                var args = new List<string> { "--game_data_root=" + data, "--user_data_root=" + Path.Combine(runtime, "profile"),
                    "--cache_root=" + Path.Combine(runtime, "cache"), "--log_file=" + Path.Combine(runtime, DateTime.Now.ToString("yyyyMMdd-HHmmss") + "-game.log"),
                    "--gpu_plugin=psu", "--resolution=720p", "--no-fullscreen", "--psu_network_dev_profile=true", "--psu_keyboard_chat=true", "--psu_network_bridge_port=" + bridge.Port };
                if (!controller.Checked) args.AddRange(new[] { "--mnk_mode", "--keybind_start=Return", "--keybind_a=Space", "--keybind_b=Backspace", "--keybind_x=X", "--keybind_y=P", "--keybind_left_trigger=Q", "--keybind_right_trigger=E", "--keybind_rstick_press=V", "--keybind_dpad_up=I", "--keybind_dpad_down=K", "--keybind_dpad_left=J", "--keybind_dpad_right=L" });
                game = Process.Start(new ProcessStartInfo(executable, PsuRelease.Settings.CommandLine(args)) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(executable) });
                status.Text = "Connected. Choose Xbox Live. In the lobby: F6 to type, Enter to send, Esc to cancel. Keep this launcher open while playing.";
                await Task.Run(() => game.WaitForExit());
                status.Text = game.ExitCode == 0 ? "Game closed. You can play again." : "The game stopped unexpectedly. Your server character is retained.";
            } catch (AuthenticationException) { status.Text = "Server identity did not match your invitation. Ask the host for an updated invitation."; }
            catch (Exception ex) { status.Text = ex.Message; }
            finally { if (bridge != null) { bridge.Dispose(); bridge = null; } if (game != null) { game.Dispose(); game = null; } busy = false; play.Enabled = import.Enabled = browse.Enabled = controller.Enabled = true; }
        }
    }

    public static class Program {
        [STAThread] public static int Main(string[] args) {
            // Headless bridge/check mode exercises the same transport as the GUI.
            if (args.Length == 3 && (args[0] == "--check" || args[0] == "--bridge")) {
                try {
                    using (var bridge = new Bridge(ConnectionProfile.Load(args[1]))) {
                        if (args[0] == "--check") { bridge.Check().GetAwaiter().GetResult(); File.WriteAllText(args[2], "{\"ok\":true}"); }
                        else { bridge.Start().GetAwaiter().GetResult(); File.WriteAllText(args[2], "{\"ok\":true,\"port\":" + bridge.Port + "}"); Thread.Sleep(Timeout.Infinite); }
                    }
                    return 0;
                } catch { File.WriteAllText(args[2], "{\"ok\":false}"); return 1; }
            }
            Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
            try { Application.Run(new OnlineForm()); return 0; }
            catch (Exception ex) { MessageBox.Show(ex.Message, "PSU Community", MessageBoxButtons.OK, MessageBoxIcon.Error); return 1; }
        }
    }
}
