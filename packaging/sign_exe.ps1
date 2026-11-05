# 给打包后的 exe 加 Authenticode 数字签名。
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File packaging\sign_exe.ps1
#   powershell -ExecutionPolicy Bypass -File packaging\sign_exe.ps1 -ExePath "dist\体检中心台账\体检中心台账.exe"
#
# 说明：
#   * 默认按证书主题找本机的内部自签名证书（CurrentUser\My，需含私钥）；
#   * 想用买的 CA 证书时，把 -Thumbprint 换成新证书指纹即可，脚本不用改；
#   * 时间戳服务器失败不影响签名本身，只是签名会随证书到期一起失效。
param(
    [string]$ExePath = "dist\体检中心台账\体检中心台账.exe",
    [string]$Thumbprint = "",
    [string]$TimestampServer = "http://timestamp.digicert.com",
    [string]$Subject = "CN=体检中心台账, O=体检中心, C=CN"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $ExePath)) {
    Write-Error "找不到要签名的文件：$ExePath（先执行 PyInstaller 打包）"
    exit 2
}

if ($Thumbprint) {
    $cert = Get-Item "Cert:\CurrentUser\My\$Thumbprint" -ErrorAction SilentlyContinue
} else {
    $cert = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert |
        Where-Object { $_.Subject -eq $Subject -and $_.HasPrivateKey } |
        Sort-Object NotAfter -Descending |
        Select-Object -First 1
}

if (-not $cert) {
    Write-Error "没有可用的代码签名证书。先执行 packaging\codesign\新建证书.ps1，或传入 -Thumbprint。"
    exit 3
}

if (-not $cert.HasPrivateKey) {
    Write-Error "证书 $($cert.Thumbprint) 没有私钥，无法签名（可能只导入了公钥）。"
    exit 4
}

Write-Host "证书     : $($cert.Subject)"
Write-Host "指纹     : $($cert.Thumbprint)"
Write-Host "有效期至 : $($cert.NotAfter)"
Write-Host "签名文件 : $ExePath"

# Set-AuthenticodeSignature 会整体替换 PE 里的证书表，重复签名不会叠加。
$previous = Get-AuthenticodeSignature -FilePath $ExePath
if ($previous.Status -ne "NotSigned") {
    Write-Host "该文件已有签名（$($previous.Status)），将用当前证书覆盖"
}

try {
    $result = Set-AuthenticodeSignature -FilePath $ExePath -Certificate $cert -TimestampServer $TimestampServer -HashAlgorithm SHA256
} catch {
    Write-Warning "带时间戳签名失败（$($_.Exception.Message)），改为不带时间戳"
    $result = Set-AuthenticodeSignature -FilePath $ExePath -Certificate $cert -HashAlgorithm SHA256
}

$result | Format-List Status, StatusMessage, SignerCertificate

if ($result.Status -ne "Valid") {
    Write-Error "签名无效：$($result.Status) / $($result.StatusMessage)"
    exit 1
}

Write-Host ""
Write-Host "签名完成。注意：自签名证书不会被 Windows 默认信任——"
Write-Host "  * 本机可用『安装到受信任的发布者』消除提示（见 packaging\codesign\README.md）"
Write-Host "  * 想让所有电脑都不提示，必须购买 CA 代码签名证书后重签"
exit 0
