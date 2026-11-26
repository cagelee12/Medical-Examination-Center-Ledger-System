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
    [string]$Subject = "CN=李刻勤, O=体检中心, C=CN"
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

# 先尝试带时间戳（证书到期后旧签名仍有效）；失败则退回不带时间戳。
# 注意：网络不通时 Set-AuthenticodeSignature 不一定抛异常，而是返回
# Status=UnknownError(0x80072ee2)，所以两种失败都要判。
$result = $null
try {
    $result = Set-AuthenticodeSignature -FilePath $ExePath -Certificate $cert `
        -TimestampServer $TimestampServer -HashAlgorithm SHA256
} catch {
    Write-Warning "带时间戳签名抛异常：$($_.Exception.Message)"
}

# 自签名证书在本机默认不受信任，Set-AuthenticodeSignature 会返回
# UnknownError / "在不受信任的根证书中终止"。这不是签名失败——
# 签名本身已写入，只是证书链没通过。所以"带时间戳"这一步用它判断即可。
if ($null -eq $result -or $result.Status -ne "Valid") {
    if ($result) {
        Write-Warning "带时间戳未成功（$($result.Status)），改为不带时间戳重签"
    }
    $result = Set-AuthenticodeSignature -FilePath $ExePath -Certificate $cert -HashAlgorithm SHA256
}

$sig = Get-AuthenticodeSignature -FilePath $ExePath
Write-Host ""
Write-Host ("签名状态：" + $sig.Status)
Write-Host ("状态说明：" + $sig.StatusMessage)

$untrusted = $sig.StatusMessage -match '不受信任|UntrustedRoot|not trusted|untrusted'
$hasSigner = $null -ne $sig.SignerCertificate

if ($sig.Status -eq "Valid") {
    Write-Host "签名校验：Valid（证书链受信任）"
} elseif ($hasSigner -and $untrusted) {
    Write-Host "签名校验：签名已写入且证书可读，但根证书不受本机信任（自签名的正常状态）"
    Write-Host "  → 双击时 Windows 仍会提示「未知发布者」，属预期。"
} else {
    Write-Error "签名失败：$($sig.Status) / $($sig.StatusMessage)"
    exit 1
}

Write-Host ""
Write-Host "签名者：$($sig.SignerCertificate.Subject)"
Write-Host "  * 本机想让提示消失：把公钥证书装进『受信任的发布者』"
Write-Host "    （见 packaging\codesign\README.md，需管理员权限）"
Write-Host "  * 想让所有电脑都不提示：必须购买 CA 代码签名证书后重签"
exit 0
