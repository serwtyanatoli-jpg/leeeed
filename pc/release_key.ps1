# Dot-sourced by build_exe.ps1. The private key stays in the Windows user profile.
function Open-ReleaseKey([switch]$Create) {
    $params = [Security.Cryptography.CspParameters]::new(24)
    $params.KeyContainerName = 'leeeed.windows.releases.v1'
    if (-not $Create) {
        $params.Flags = [Security.Cryptography.CspProviderFlags]::UseExistingKey
    }
    $key = [Security.Cryptography.RSACryptoServiceProvider]::new(3072, $params)
    $key.PersistKeyInCsp = $true
    return $key
}

function Write-ReleaseSignature($Key, [string]$Version, [string]$Executable) {
    $digest = (Get-FileHash -LiteralPath $Executable -Algorithm SHA256).Hash.ToLowerInvariant()
    $message = [Text.Encoding]::ASCII.GetBytes("leeeed/$Version/$digest")
    $signature = $Key.SignData($message, 'SHA256')
    [IO.File]::WriteAllBytes("$Executable.sig", $signature)
}
