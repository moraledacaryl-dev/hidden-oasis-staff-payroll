using System.Diagnostics;
using System.Net.Http;
using System.Text.Json;

internal static class Program {
    [STAThread] static void Main() {
        using var mutex = new Mutex(true, "Local\\HiddenOasisStaffTraining", out bool first);
        if (!first) { MessageBox.Show("Staff training is already open. Use its existing window."); return; }
        ApplicationConfiguration.Initialize(); Application.Run(new TrainingWindow());
    }
}
internal sealed class TrainingWindow : Form {
    const string Url = "http://127.0.0.1:3440/training";
    readonly string data = Environment.GetEnvironmentVariable("STAFF_TRAINING_DATA") ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "HiddenOasis", "StaffTraining");
    Process? runtime;
    readonly Label status = new() { AutoSize = true, MaximumSize = new Size(440, 100), Text = "Ready to start" };
    readonly Button start = new() { Text = "Start training", AutoSize = true };
    readonly Button stop = new() { Text = "Stop training", AutoSize = true, Enabled = false };
    readonly Button backup = new() { Text = "Back up learning", AutoSize = true };
    CancellationTokenSource? startup;
    public TrainingWindow() {
        Text = "Hidden Oasis Staff Training"; ClientSize = new Size(530, 450); FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false;
        var layout = new FlowLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(30), FlowDirection = FlowDirection.TopDown, WrapContents = false };
        layout.Controls.Add(new Label { Text = "HIDDEN OASIS", AutoSize = true, ForeColor = Color.DarkOliveGreen });
        layout.Controls.Add(new Label { Text = "Staff & Payroll Training", Font = new Font("Georgia", 23), AutoSize = true, Margin = new Padding(0, 22, 0, 16) });
        layout.Controls.Add(new Label { Text = "Fictional records. Practical lessons.\nYour progress stays on this computer.", AutoSize = true, Margin = new Padding(0, 0, 0, 24) });
        layout.Controls.Add(status);
        var buttons = new FlowLayoutPanel { AutoSize = true, Margin = new Padding(0, 20, 0, 14) }; buttons.Controls.Add(start); buttons.Controls.Add(stop); layout.Controls.Add(buttons);
        var folder = new Button { Text = "Training data folder", AutoSize = true }; folder.Click += (_, _) => { if (Directory.Exists(data)) Process.Start(new ProcessStartInfo(data) { UseShellExecute = true }); };
        layout.Controls.Add(folder); layout.Controls.Add(backup);
        layout.Controls.Add(new Label { Text = "Keep this window open while you practice. Closing it stops\nthe training services. See the included Trainer guide.", AutoSize = true, Margin = new Padding(0, 20, 0, 0) });
        Controls.Add(layout);
        start.Click += async (_, _) => { if (runtime != null && !runtime.HasExited) OpenBrowser(); else await StartTraining(); };
        stop.Click += (_, _) => StopTraining(); backup.Click += async (_, _) => await Backup();
        Shown += async (_, _) => await StartTraining(); FormClosing += (_, _) => StopTraining();
    }
    Process Child(params string[] args) {
        var info = new ProcessStartInfo(Path.Combine(AppContext.BaseDirectory, "StaffTrainingRuntime", "StaffTrainingRuntime.exe")) { UseShellExecute = false, CreateNoWindow = true };
        foreach (var arg in args) info.ArgumentList.Add(arg); info.ArgumentList.Add("--data"); info.ArgumentList.Add(data);
        var inherited = new Dictionary<string, string?>();
        foreach (var key in new[] { "SystemRoot", "WINDIR", "TEMP", "TMP", "PATH", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "COMSPEC" }) inherited[key] = Environment.GetEnvironmentVariable(key);
        info.Environment.Clear(); foreach (var pair in inherited) if (pair.Value != null) info.Environment[pair.Key] = pair.Value;
        return Process.Start(info) ?? throw new Exception("Packaged training runtime missing");
    }
    async Task StartTraining() {
        start.Enabled = false; stop.Enabled = true; backup.Enabled = false; status.Text = "Opening your practice…";
        var cancellation = new CancellationTokenSource(); startup = cancellation;
        try {
            var child = Child("--serve"); runtime = child;
            using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(2) };
            for (int i = 0; i < 120; i++) {
                cancellation.Token.ThrowIfCancellationRequested();
                if (child.HasExited) throw new Exception("Could not open training. Ask your trainer to check launcher-error.log and the logs folder.");
                try {
                    using var response = await client.GetAsync("http://127.0.0.1:3440/api/training/catalogue", cancellation.Token);
                    using var doc = JsonDocument.Parse(await response.Content.ReadAsStringAsync(cancellation.Token));
                    if (response.IsSuccessStatusCode && doc.RootElement.GetProperty("environment").GetString() == "isolated-training") { start.Text = "Open training"; start.Enabled = true; status.Text = "Training is running on this computer"; OpenBrowser(); return; }
                } catch (HttpRequestException) {} catch (TaskCanceledException) { cancellation.Token.ThrowIfCancellationRequested(); }
                await Task.Delay(300, cancellation.Token);
            }
            throw new Exception("Training took too long to open. Stop it and try again.");
        } catch (OperationCanceledException) {} catch (Exception e) { StopTraining(); status.Text = e.Message; }
    }
    void OpenBrowser() => Process.Start(new ProcessStartInfo(Url) { UseShellExecute = true });
    void StopTraining() {
        startup?.Cancel();
        if (runtime != null && !runtime.HasExited) { runtime.Kill(entireProcessTree: true); runtime.WaitForExit(8000); }
        runtime?.Dispose(); runtime = null; start.Text = "Start training"; start.Enabled = true; stop.Enabled = false; backup.Enabled = true; status.Text = "Stopped. Your saved learning is kept.";
    }
    async Task Backup() {
        using var dialog = new SaveFileDialog { FileName = "Staff-training-backup-" + DateTime.Now.ToString("yyyyMMdd-HHmmss") + ".zip", Filter = "Training backup|*.zip", OverwritePrompt = true };
        if (dialog.ShowDialog() != DialogResult.OK) return;
        backup.Enabled = false;
        try { using var child = Child("--backup", dialog.FileName); await child.WaitForExitAsync(); status.Text = child.ExitCode == 0 ? "Backup saved with your trainer records." : "Backup was not saved. Choose a new filename and check the Trainer guide."; }
        catch (Exception e) { status.Text = e.Message; } finally { backup.Enabled = true; }
    }
}
