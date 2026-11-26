# 代码签名说明（内部自签名）

## 一句话结论

exe 现在带 **Authenticode 数字签名**，能证明「这个文件从打包后被改过一个字节就验不过」。
但因为证书是**自己签的**、不是权威 CA 买的，Windows 默认仍然会提示「未知发布者」。
这两件事不矛盾：签名保证**完整性**，证书受不受信任决定**提示弹不弹**。

## 三种做法对比

| 做法 | 提示是否消失 | 成本 | 适用 |
|---|---|---|---|
| 不签名 | 提示「未知发布者」 | 0 | 现状（v1.9.6 之前） |
| 内部自签名 + 目标机信任证书 | **本机消失**，其他机器仍提示 | 0 元，需在每台机器装一次证书 | **本项目采用** |
| 购买 CA 代码签名证书（OV/EV） | 所有机器都不提示 | 约 ¥1000–4000/年 | 将来对外分发时 |

## 已经做了什么

1. 在本机 `CurrentUser\My` 建了一张代码签名证书，署名为「李刻勤」，5 年有效，私钥留在本机；
2. 公钥导出为 `李刻勤-自签名.cer`（**可以随程序一起拷给前台机**）；
3. `packaging\sign_exe.ps1` 在打包后给 exe 签名并校验结果；
4. 交付包里的 exe 已签好，属性 → 数字签名 里能看到签名者「李刻勤」。

## 在目标电脑上消除「未知发布者」提示

只对**内部可信机器**做，且需要管理员权限：

```powershell
# 1) 导入公钥到「受信任的根证书颁发机构」与「受信任的发布者」
Import-Certificate -FilePath "李刻勤-自签名.cer" -CertStoreLocation Cert:\LocalMachine\Root
Import-Certificate -FilePath "李刻勤-自签名.cer" -CertStoreLocation Cert:\LocalMachine\TrustedPublisher
```

第一条让系统信任这张证书签发的任何东西，**只应在内部机器上做**；
第二条让 SmartScreen 认这个发布者，双击不再弹窗。
执行完重新双击 exe 验证；如果仍提示，右键 exe → 属性 → 解除锁定（Unblock）。

撤销信任：

```powershell
Get-ChildItem Cert:\LocalMachine\Root | Where-Object { $_.Subject -like "*体检中心台账*" } | Remove-Item
Get-ChildItem Cert:\LocalMachine\TrustedPublisher | Where-Object { $_.Subject -like "*体检中心台账*" } | Remove-Item
```

## 重新生成证书（换机 / 过期）

```powershell
powershell -ExecutionPolicy Bypass -File packaging\codesign\新建证书.ps1
powershell -ExecutionPolicy Bypass -File packaging\sign_exe.ps1
```

换证书后，前台机上要重新导入新的 `.cer`，旧证书的信任可以删掉。

## 将来买正式证书

拿到 CA 证书（.pfx）后导入 `CurrentUser\My`，然后用指纹签名，脚本无需改动：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\sign_exe.ps1 -Thumbprint <新证书指纹>
```

## 关于旧证书

早期版本的证书署名是「体检中心台账」，现已由「李刻勤」版取代，旧的 `.cer` 文件已删除。
旧证书仍留在本机证书存储里（`CurrentUser\My`），不影响使用。如需清理，在终端执行：

```powershell
Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert | Where-Object { $_.Subject -like "*CN=体检中心台账*" } | Remove-Item
```

清理后，用旧证书签过的 exe 将无法再验证签名——按需决定是否保留。

## 注意

- 私钥只在本机证书存储里，**没有**写进仓库；换电脑必须重新生成并重签。
- 时间戳服务器不可达时会自动降级为「不带时间戳」签名：签名仍有效，但证书到期后旧签名会一起失效。
- 签名必须发生在 PyInstaller 打包**之后**；重新打包会覆盖 exe，签名需重做。
