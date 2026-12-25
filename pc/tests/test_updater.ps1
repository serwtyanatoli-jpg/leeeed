# Windows integration test. Isolated installation, test key, profile and child processes.
$ErrorActionPreference = 'Stop'
$root = Join-Path ([IO.Path]::GetTempPath()) ("leeeed test " + [guid]::NewGuid().ToString('N'))
$compiler = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$pc = Split-Path $PSScriptRoot
. (Join-Path $pc 'release_key.ps1')
$previousProfile = $env:APPDATA
$env:APPDATA = $root
$key = [Security.Cryptography.RSACryptoServiceProvider]::new(3072)
$key.PersistKeyInCsp = $false
New-Item -ItemType Directory -Path "$root\LuminaLED" | Out-Null
Push-Location $root
try {
    [IO.File]::WriteAllText("$root\test.xml", $key.ToXmlString($false))
    & $compiler /nologo /target:winexe /platform:x64 /resource:test.xml,release.xml /out:Updater.exe "$pc\Updater.cs"
    if ($LASTEXITCODE) { throw 'Updater compilation failed' }
    @'
using System;
using System.IO;
using System.Diagnostics;
using System.Threading;
class Fixture {
    static void RecordStartup(string result) {
        using (var app = Process.GetCurrentProcess())
            File.WriteAllLines("started.tmp", new[] { result, app.Id.ToString() });
        File.Move("started.tmp", "started");
    }

    static int Main(string[] args) {
        string config = Path.Combine(Environment.GetEnvironmentVariable("APPDATA"), "LuminaLED", "config.json");
#if NEW
        if (File.Exists("crash")) {
            File.WriteAllText(config, "broken");
            return 10;
        }
        using (var ready = EventWaitHandle.OpenExisting(Environment.GetEnvironmentVariable("LEEEED_READY_EVENT")))
            ready.Set();
        Thread.Sleep(2600);
        RecordStartup(Environment.GetEnvironmentVariable("LEEEED_UPDATE_RESULT"));
        return 0;
#else
        if (Environment.GetEnvironmentVariable("LEEEED_UPDATE_RESULT") == "rollback") {
            RecordStartup("rollback");
            return 0;
        }
        var pid = Process.GetCurrentProcess().Id;
        string package = Path.GetFullPath(@".leeeed-test\leeeed.exe");
        var helper = Process.Start(new ProcessStartInfo(Path.GetFullPath("Updater.exe"),
            pid + " \"" + package + "\" 4.10.0") { UseShellExecute = false });
        File.WriteAllText("helper.pid", helper.Id.ToString());
        for (int i = 0; i < 1200; i++) {
            if (File.Exists(package + ".ready")) return 0;
            if (helper.HasExited) return helper.ExitCode;
            Thread.Sleep(50);
        }
        return 9;
#endif
    }
}
'@ | Set-Content -Path Fixture.cs -Encoding ASCII
    & $compiler /nologo /target:winexe /platform:x64 /out:old.exe Fixture.cs
    if ($LASTEXITCODE) { throw 'Old fixture compilation failed' }
    & $compiler /nologo /target:winexe /platform:x64 /define:NEW /out:new.exe Fixture.cs
    if ($LASTEXITCODE) { throw 'New fixture compilation failed' }
    $config = "$root\LuminaLED\config.json"
    $package = "$root\.leeeed-test\leeeed.exe"
    foreach ($case in 'tampered','success','rollback') {
        New-Item -ItemType Directory -Path .leeeed-test | Out-Null
        Copy-Item old.exe 'My LED.exe' -Force
        Copy-Item new.exe $package
        Write-ReleaseSignature $key '4.10.0' $package
        if ($case -eq 'tampered') { [IO.File]::AppendAllText($package, 'x') }
        if ($case -eq 'rollback') { New-Item -ItemType File -Path crash | Out-Null }
        $preferences = '{"brightness":37,"scenes":[{"id":"custom_1","name":"Мой свет"}]}'
        [IO.File]::WriteAllText($config, $preferences)
        $parent = Start-Process -FilePath "$root\My LED.exe" -WorkingDirectory $root -WindowStyle Hidden -PassThru
        if (-not $parent.WaitForExit(90000)) { throw "Parent timeout in $case" }
        if ($case -eq 'tampered') {
            if ($parent.ExitCode -ne 2) { throw "Signature verification failed: $($parent.ExitCode)" }
        } else {
            if ($parent.ExitCode -ne 0) { throw "Handoff failed: $($parent.ExitCode)" }
            $expected = if ($case -eq 'success') { '4.10.0' } else { 'rollback' }
            $helper = Get-Process -Id ([int](Get-Content 'helper.pid' -Raw)) -ErrorAction SilentlyContinue
            if ($helper -and -not $helper.WaitForExit(120000)) { throw "Installer timeout in $case" }
            for ($i = 0; $i -lt 200 -and -not (Test-Path started); $i++) { Start-Sleep -Milliseconds 100 }
            if (-not (Test-Path started)) {
                Get-ChildItem -Force -Recurse | Format-Table Name,Length | Out-Host
                Get-Content '.\LuminaLED\leeeed.log' -ErrorAction SilentlyContinue | Out-Host
                throw "No startup confirmation in $case"
            }
            $result, $appId = Get-Content -LiteralPath 'started'
            if ($result -ne $expected) { throw "Wrong result in $case" }
            $app = Get-Process -Id ([int]$appId) -ErrorAction SilentlyContinue
            if ($app -and $app.Path -eq "$root\My LED.exe" -and -not $app.WaitForExit(10000)) {
                throw "Fixture did not exit in $case"
            }
            Remove-Item -LiteralPath 'started'
        }
        $image = if ($case -eq 'success') { 'new.exe' } else { 'old.exe' }
        if ((Get-FileHash 'My LED.exe').Hash -ne (Get-FileHash $image).Hash) { throw "Wrong image in $case" }
        if ([IO.File]::ReadAllText($config) -cne $preferences) { throw "Settings lost in $case" }
        Write-Host "[OK] $case - executable and config verified"
    }
} finally {
    Pop-Location
    $env:APPDATA = $previousProfile
    $key.Dispose()
    $testFolder = Get-Item -LiteralPath $root
    if ($testFolder.Parent.FullName -eq ([IO.Path]::GetTempPath()).TrimEnd('\') -and $testFolder.Name -match '^leeeed test [a-f0-9]{32}$') {
        Remove-Item -LiteralPath $testFolder.FullName -Recurse -Force
    }
}
