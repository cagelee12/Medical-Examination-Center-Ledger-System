# 创建内部代码签名证书（自签名）。
#
# 什么时候需要执行：
#   * 第一次在一台新机器上打包；
#   * 证书过期（默认 5 年）；
#   * 换了电脑，旧私钥带不过去。
#
# 执行后私钥留在当前用户的证书存储里（CurrentUser\My），公钥导出到本目录，
# 用于在目标电脑上「安装到受信任的发布者」。私钥不会写进仓库。
param(
    [string]$Subject = "CN=李刻勤, O=体检中心, C=CN",
    [string]$CerFile = "李刻勤-自签名.cer",
    [int]$Years = 5
)

$ErrorActionPreference = "Stop"

$existing = Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert -ErrorAction SilentlyContinue |
    Where-Object { $_.Subject -eq $Subject -and $_.HasPrivateKey -and $_.NotAfter -gt (Get-Date) } |
    Sort-Object NotAfter -Descending |
    Select-Object -First 1

if ($existing) {
    Write-Host "已存在可用证书，直接复用："
    $cert = $existing
} else {
    Write-Host "新建证书：$Subject"
    $cert = New-SelfSignedCertificate `
        -Type CodeSigningCert `
        -Subject $Subject `
        -KeyUsage DigitalSignature `
        -FriendlyName "李刻勤 内部代码签名" `
        -CertStoreLocation Cert:\CurrentUser\My `
        -NotAfter (Get-Date).AddYears($Years) `
        -KeyExportPolicy Exportable
}

$target = Join-Path $PSScriptRoot $CerFile
Export-Certificate -Cert $cert -FilePath $target -Force | Out-Null

Write-Host ""
Write-Host "证书主题 : $($cert.Subject)"
Write-Host "指纹     : $($cert.Thumbprint)"
Write-Host "有效期至 : $($cert.NotAfter)"
Write-Host "公钥文件 : $target"
Write-Host ""
Write-Host "下一步：打包后执行 packaging\sign_exe.ps1"
