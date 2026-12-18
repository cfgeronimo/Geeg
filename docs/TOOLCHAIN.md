# Toolchain

What Phase 2 needs to build on this laptop, as installed on 2026-12-18 for the first slice
(`docs/FIRST_SLICE.md`, task T1). Every version below was printed by the tool itself after the
install, from a new process that read the PATH from the registry.

## Disk check first

Drive C: had 24.3 GB free before the installs, above the 15 GB limit the task sets. After them it
had 20.4 GB free.

## Installed for Phase 2

| Tool | Version | Where | How |
|---|---|---|---|
| `rustup` | 1.29.4 | `%USERPROFILE%\.cargo`, `%USERPROFILE%\.rustup` (634 MB) | `rustup-init.exe` from `static.rust-lang.org`, checked against its published SHA-256. Profile `minimal`. No elevation |
| `rustc` | 1.100.1 (20ddd0171 2026-11-25) | the same | Toolchain `1.100.1-x86_64-pc-windows-msvc`, the stable release that day |
| `cargo` | 1.100.1 (3acc79c0c 2026-11-05) | the same | With the toolchain |
| `rustfmt` | 1.11.0-stable | the same | Component `rustfmt` |
| `clippy` | 0.1.100 | the same | Component `clippy` |
| Node.js | v26.15.1, the long-term support release "Lithium" | `%LOCALAPPDATA%\Programs\nodejs\node-v26.15.1-win-x64` (108 MB) | The official zip from `nodejs.org`, checked against `SHASUMS256.txt`. `node.exe` carries a valid OpenJS Foundation signature. No elevation |
| `npm` | 11.21.3 | the same | Comes with Node.js |
| Microsoft C++ build tools | Visual Studio Build Tools 2022, 17.14.38010.16 | `C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools` | `winget install Microsoft.VisualStudio.2022.BuildTools`, quiet, with the two components below. This is the one install that asked for elevation |
| MSVC compiler and linker | 14.44.35207 (x64 and x86) | under the build tools | Component `Microsoft.VisualStudio.Component.VC.Tools.x86.x64` |
| Windows SDK | 10.0.26100.0 | `C:\Program Files (x86)\Windows Kits\10` | Component `Microsoft.VisualStudio.Component.Windows11SDK.26100` |
| Perl | Strawberry Perl 5.42.3.1, 64-bit, portable | `%LOCALAPPDATA%\Programs\strawberry-perl-5.42.3.1` (172 MB: only its `perl` folder was unpacked) | The portable zip from the Strawberry Perl releases on GitHub, checked against the SHA-256 GitHub publishes for it. No elevation. It is not on the PATH: the user variable `OPENSSL_SRC_PERL` points the OpenSSL build at `perl.exe` |

Vite 8.4.4 asks for Node `^20.19.0 || >=22.12.0`; Node 26.15.1 meets it.

Build Tools 2022 was chosen over Build Tools 2026 (18.13.2), which winget also offers. Both work
with Rust 1.100; the older one is the one every build script in the dependency tree is sure to
find.

## Already on the laptop, used as it is

| Tool | Version | Where |
|---|---|---|
| WebView2 runtime | 159.0.4402.55 | System |
| JDK 17 | 17 | `C:\Android\jdk-17`. The `java` on PATH is Java 8, so Gradle runs set `JAVA_HOME` |
| Android SDK | platform 35, build-tools 35.0.0 | `C:\Android\sdk`. Gradle runs set `ANDROID_HOME` |
| Gradle | 8.10.2 | The wrapper, from the user's Gradle cache |
| git, GitHub CLI | 2.56.0, 2.106.1 | System |
| Python | 3.15.2 | The `py` launcher |

## What changed outside the repository

- The user variable `OPENSSL_SRC_PERL` was set, as described above.
- The user PATH gained two entries: `%USERPROFILE%\.cargo\bin` (added by rustup) and the Node.js
  folder above. A terminal opened after the install finds `cargo`, `rustc`, `node` and `npm`.
- Visual Studio Build Tools 2022 is a system install.
- Nothing was written in `C:\Geeg` except the heavy-job lock while the build tools installed.

## Undoing it

| Tool | Remove with |
|---|---|
| Rust | `rustup self uninstall` |
| Node.js | Delete its folder and take its entry out of the user PATH |
| Build tools | `winget uninstall Microsoft.VisualStudio.2022.BuildTools` |
| Perl | Delete its folder and the user variable `OPENSSL_SRC_PERL` |

## Why Perl

SQLCipher needs a crypto library, and on Windows the `rusqlite` crate builds OpenSSL from source
for it (ADR 0007). OpenSSL's build is driven by Perl and needs a native Windows Perl; the one that
comes with Git does not work for it. NASM is not installed, so OpenSSL is built without assembly
code, which is slower but correct.

That first build of OpenSSL (3.6.3) and SQLCipher (4.22.0) took 10 minutes 21 seconds on this
laptop, in one hold of the heavy-job lock. It is not repeated while the `target` folder stays.

## Not installed

- NASM, Docker and `uv`. Nothing in the first slice needs them.

## Pins

The Rust version is pinned in `rust-toolchain.toml`. Crate versions are pinned by `Cargo.lock`,
and Node package versions by `laptop/package-lock.json`. Both lock files are committed.
