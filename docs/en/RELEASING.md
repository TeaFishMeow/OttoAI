# Publishing a release

Push a version tag and the GitHub Actions [Release](../../.github/workflows/release.yml) workflow does the rest.

## For every release

1. Bump `__version__` in `sdd/__init__.py` and add a section for this release to `CHANGELOG.md` (heading `## 0.8.1`).
2. After merging to `main`, tag and push:

   ```bash
   git tag v0.8.1
   git push origin v0.8.1
   ```

   Use a tag like `v0.8.1-rc.1` for pre-releases (`__version__` likewise `0.8.1-rc.1`). Pre-releases are not pushed to installed users.

3. The workflow runs, in order:

   | Stage | What it does |
   | --- | --- |
   | build | Verify the tag matches `__version__` and LICENSE is the full GPLv3 text → all tests → PyInstaller bundle with version info → collect license texts → sign `ShuoDeDaoLi.exe` → portable ZIP, signed installer, source archive, license bundle, Qt corresponding source → `SHA256SUMS.txt` → create a **draft** Release |
   | verify | Re-download from the draft Release → check each file's checksum and signature, and the exe version → install a stable version first, then overwrite-install (if available) → silent install → `--selfcheck` → launch and single-instance hand-off (installer and portable, once each) → uninstall and confirm user data survives |
   | publish | After passing, publish the draft as the official release (pre-releases are not marked latest) |

4. Add Required reviewers under **Settings → Environments → release**, and publish waits for your approval on the Actions page. Before approving you can download the draft's files and try them yourself.

If any step fails, the draft is not published. To fix release content, use a new version number and tag. For transient failures such as dependency downloads, you can manually run the workflow for the same tag on the Actions page (the draft is updated; already published Releases are not overwritten).

## One-time setup: code signing

Add under **Settings → Secrets and variables → Actions**:

| Secret | Contents |
| --- | --- |
| `WINDOWS_CERT_PFX_BASE64` | base64 of the code-signing certificate (PFX): in PowerShell `[Convert]::ToBase64String([IO.File]::ReadAllBytes('cert.pfx'))` |
| `WINDOWS_CERT_PASSWORD` | Password of the PFX |

Stable releases require both secrets. To publish a test installer, push a `vX.Y.Z-rc.N` tag. Without a certificate, the workflow marks the Windows packages unsigned and publishes them as a GitHub pre-release after install, launch and verification tests pass. Auto-update on stable releases only reads stable releases.

Internal dry runs can run Release manually from the Actions page with `allow_unsigned` checked. Unsigned packages produced this way stay in draft.

Certificate sources: open-source projects can apply for free signing from [SignPath Foundation](https://signpath.org/), or use Azure Trusted Signing or a commercial OV/EV certificate. When switching to a cloud signing service, just replace the signing commands in the "Sign application" and "Installer" steps.

**Keep the signer consistent.** In-app upgrade requires the new version and the current version to be signed by the same signer (certificate Subject). Renewing the certificate with the same Subject is fine; if the signer must change, users of that release need to download and install once manually.

## Local build

`build_windows.bat` does the same packaging (no signing, no upload); artifacts land in `release\`. [Inno Setup 6.3+](https://jrsoftware.org/isinfo.php) is needed to generate the installer; put the unofficial `ChineseSimplified.isl` into Inno Setup's `Languages` directory to get a Chinese installer UI.

The hosted Windows machine downloads the installer from the draft and uses `--package-check` to verify the bundled Qt canvas, PNGs and archives, and also checks launch and single-instance hand-off for both distribution forms. OCR, hotkeys and recording on a real desktop are verified with `ShuoDeDaoLi.exe --selfcheck`.
