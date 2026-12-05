# 发布一个版本

推一个版本标签，GitHub Actions 的 [Release](../.github/workflows/release.yml) 工作流会完成其余的事。

## 每次发布

1. 改 `sdd/__init__.py` 里的 `__version__`，在 `CHANGELOG.md` 加上这一版的一节（标题写 `## 0.8.1`）。
2. 合并到 `main` 后打标签并推送：

   ```bash
   git tag v0.8.1
   git push origin v0.8.1
   ```

   预发布用 `v0.8.1-rc.1` 这样的标签（`__version__` 也写成 `0.8.1-rc.1`）。预发布不会推送给已安装的用户。

3. 工作流依次运行：

   | 阶段 | 做什么 |
   | --- | --- |
   | build | 核对标签和 `__version__` 一致、LICENSE 是 GPLv3 全文 → 全部测试 → PyInstaller 打包并写入版本信息 → 收集许可文本 → 签名 `ShuoDeDaoLi.exe` → 便携 ZIP、签名安装包、源码包、许可合集、Qt 对应源码 → `SHA256SUMS.txt` → 创建**草稿** Release |
   | verify | 从草稿 Release 重新下载 → 核对每个文件的校验值和签名、exe 版本号 → 先装上一个稳定版再覆盖安装（有的话）→ 静默安装 → `--selfcheck` → 启动和单实例转交（安装版、便携版各一次）→ 卸载，确认用户数据还在 |
   | publish | 通过后把草稿发布为正式版（预发布不标记为 latest） |

4. 在 **Settings → Environments → release** 里加上 Required reviewers，publish 就会等你在 Actions 页面点批准。批准前可以下载草稿里的文件亲手试一遍。

任何一步失败，草稿都不会发布。修正版本内容时请使用新版本号和标签。遇到依赖下载等临时失败，可以在 Actions 页面对同一标签手动运行（草稿会被更新，已发布的 Release 不会被覆盖）。

## 一次性设置：代码签名

仓库 **Settings → Secrets and variables → Actions** 里添加：

| Secret | 内容 |
| --- | --- |
| `WINDOWS_CERT_PFX_BASE64` | 代码签名证书（PFX）的 base64：PowerShell 里 `[Convert]::ToBase64String([IO.File]::ReadAllBytes('cert.pfx'))` |
| `WINDOWS_CERT_PASSWORD` | PFX 的密码 |

稳定版需要配置这两个 Secret。需要公开测试安装包时，可以推送 `vX.Y.Z-rc.N` 标签。缺少证书时，工作流会标注 Windows 包未签名，完成安装、启动和校验测试后发布为 GitHub 预发布版。稳定版的自动更新只读取稳定发行版。

内部演练可在 Actions 页面手动运行 Release，勾选 `allow_unsigned`。这条路径生成的未签名包停在草稿。

证书来源：开源项目可以申请 [SignPath Foundation](https://signpath.org/) 的免费签名，或使用 Azure Trusted Signing、商业 OV/EV 证书。换用云签名服务时，替换工作流里 "Sign application" 和 "Installer" 两步的签名命令即可。

**签名者要保持一致。** 程序内升级要求新版和当前版本由同一签名者（证书 Subject）签名。证书续期时 Subject 不变即可；如果必须换签名者，那一版的用户需要手动下载安装一次。

## 本机构建

`build_windows.bat` 做同样的打包（不签名、不上传），产物在 `release\`。需要 [Inno Setup 6.3+](https://jrsoftware.org/isinfo.php) 才会生成安装包；把非官方的 `ChineseSimplified.isl` 放进 Inno Setup 的 `Languages` 目录，安装界面就是中文。

托管 Windows 机器从草稿下载安装包并用 `--package-check` 验证打包的 Qt 画布、PNG 和存档，同时检查两个发行形态的启动与单实例转交。真实桌面的 OCR、热键与录屏使用 `ShuoDeDaoLi.exe --selfcheck` 验证。
