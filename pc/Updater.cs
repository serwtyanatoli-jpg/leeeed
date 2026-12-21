// Separate .NET Framework process: the PyInstaller bootloader holds the
// application image open even briefly after the Python process exits.
using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

internal static class Updater
{
    static readonly string Config = Path.Combine(
        Environment.GetEnvironmentVariable("APPDATA"), "LuminaLED", "config.json");

    static bool Verify(string package, string version)
    {
        using (var rsa = new RSACryptoServiceProvider())
        using (var reader = new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("release.xml")))
        using (var sha = SHA256.Create())
        using (var file = File.OpenRead(package))
        {
            rsa.PersistKeyInCsp = false;
            rsa.FromXmlString(reader.ReadToEnd());
            string digest = BitConverter.ToString(sha.ComputeHash(file)).Replace("-", "").ToLowerInvariant();
            byte[] message = Encoding.ASCII.GetBytes("leeeed/" + version + "/" + digest);
            return rsa.VerifyData(message, "SHA256", File.ReadAllBytes(package + ".sig"));
        }
    }

    static void Retry(Action operation)
    {
        for (int attempt = 0; ; attempt++)
        {
            try { operation(); return; }
            catch (IOException) { if (attempt >= 80) throw; }
            catch (UnauthorizedAccessException) { if (attempt >= 80) throw; }
            Thread.Sleep(150);
        }
    }

    static Process Launch(string target, string result, string readyEvent)
    {
        var info = new ProcessStartInfo(target) {
            UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(target)
        };
        info.EnvironmentVariables["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
        info.EnvironmentVariables["LEEEED_UPDATE_RESULT"] = result;
        info.EnvironmentVariables["LEEEED_READY_EVENT"] = readyEvent;
        return Process.Start(info);
    }

    static bool TryStart(string target, string version)
    {
        string name = @"Local\leeeed-ready-" + Guid.NewGuid().ToString("N");
        using (var ready = new EventWaitHandle(false, EventResetMode.ManualReset, name))
        using (var app = Launch(target, version, name))
        {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed.TotalSeconds < 90)
            {
                if (app.HasExited) return false;
                if (ready.WaitOne(200)) return !app.WaitForExit(2000);
            }
            // Stop only this attempted launch, including its onefile child.
            var stop = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "taskkill.exe"),
                "/T /F /PID " + app.Id) { UseShellExecute = false, CreateNoWindow = true };
            if (!app.HasExited)
                using (var task = Process.Start(stop)) task.WaitForExit(10000);
            return false;
        }
    }

    static void Install(string target, string package, string version)
    {
        string previous = package + ".previous";
        string snapshot = Config + "." + Guid.NewGuid().ToString("N") + ".bak";
        bool replaced = false;
        try
        {
            if (!Verify(package, version)) throw new InvalidDataException("Signature mismatch");
            File.Copy(Config, snapshot);
            Retry(() => File.Replace(package, target, previous));
            replaced = true;
            if (TryStart(target, version))
            {
                TryDelete(previous);
                TryDelete(snapshot);
                return;
            }
        }
        catch (Exception error) { Log(error); }

        if (replaced)
        {
            Retry(() => File.Replace(previous, target, null));
            Retry(() => {
                if (File.Exists(Config)) File.Replace(snapshot, Config, null);
                else File.Move(snapshot, Config);
            });
        }
        else TryDelete(snapshot);
        Launch(target, replaced ? "rollback" : "failed", "").Dispose();
    }

    static void Log(Exception error)
    {
        try { File.AppendAllText(Path.Combine(Path.GetDirectoryName(Config), "leeeed.log"),
            DateTime.Now + " [updater] " + error + Environment.NewLine); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    static void TryDelete(string path)
    {
        try { File.Delete(path); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }

    static int Main(string[] args)
    {
        if (args.Length != 3) return 1;
        string package = Path.GetFullPath(args[1]);
        var stage = new DirectoryInfo(Path.GetDirectoryName(package));
        if (Path.GetFileName(package) != "leeeed.exe" || !stage.Name.StartsWith(".leeeed-")) return 1;
        string version = args[2];
        bool committed = false;
        try
        {
            using (var parent = Process.GetProcessById(int.Parse(args[0])))
            {
                // GetProcessById does not retain a process handle by default.
                // Open it before signalling readiness so ExitCode remains available.
                if (parent.Handle == IntPtr.Zero) return 3;
                string target = parent.MainModule.FileName;
                if (!Verify(package, version)) return 2;
                File.WriteAllText(package + ".ready", "");
                if (!parent.WaitForExit(60000) || parent.ExitCode != 0) return 3;
                committed = true;
                Install(target, package, version);
            }
            return 0;
        }
        catch (Exception error)
        {
            Log(error);
            if (committed)
                MessageBox.Show("Не удалось завершить обновление. Проверьте leeeed.log. Папка резервной копии:\n"
                    + Path.GetDirectoryName(package), "leeeed");
            return 1;
        }
        finally
        {
            TryDelete(package + ".ready");
            TryDelete(package + ".sig");
            TryDelete(package);
            try { Directory.Delete(Path.GetDirectoryName(package)); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }
}
