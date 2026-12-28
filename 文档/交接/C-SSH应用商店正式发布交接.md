# C-SSH 应用商店正式发布交接

**XrayC Panel 2026.12.29 已发布。** 发布日期为 2026-12-28（UTC）。`2026.12.29` 是递增的发布编号。产品 `xrayc`，合同版本为整数 `1`，签名清单 `publication=published`。正式源为 `https://suiyuebaobao.github.io/XrayC/2026.12.29/`。C-SSH 可直接使用本页数据更新商店，原有安装无需重新接管。

## 1. C-SSH 接入顺序

1. 独立固定下表的公钥指纹、验证器和引导程序摘要。锁定目标版本及正式目录。新装用 `install`，旧版 `2026.12.28` 直接用 `upgrade`，沿用原实例名及根目录。先 `plan`，按用户确认的下载量传 `--max-download`。详见[引导程序命令及返回字段](./C-SSH轻量安装与增量更新.md)。
2. 完整离线包仍可用原 `verify.py --require-published` 验证和解包，或显式传 `--mode full`。离线部署只需要一个架构的压缩包、清单、签名、`xrayc-panel.sha256` 及独立信任材料。缺少索引、损坏或网络错误不得自动降级。
3. 只在 `ok=true`、`state=running`、`healthy=true` 且版本、实例正确时展示入口。首次安装仅在 `claim_available=true` 时领取管理员首密，沿用商店加密保存流程。升级不重新分配账号。商店客户端的条目切换与端到端验收仍由 C-SSH 完成，本次未改 C-SSH 项目、生产实例或自动升级任何用户。

## 2. 信任材料

| 项目 | 固定值 |
| --- | --- |
| [发布策略](https://raw.githubusercontent.com/suiyuebaobao/XrayC/587bf7392c5e6796ce4fef4aee845ab27cee4f57/deploy/panel-github/2026.12.29.json) | `deploy/panel-github/2026.12.29.json`，绑定版本输入、验证器及引导程序 |
| [正式公钥 PEM](https://raw.githubusercontent.com/suiyuebaobao/XrayC/587bf7392c5e6796ce4fef4aee845ab27cee4f57/deploy/panel-github/release-2026.12.29.pem) | `deploy/panel-github/release-2026.12.29.pem` |
| SPKI DER SHA-256 指纹 | `sha256:42b96e0a5ba389e91f9ca903a065a188231d89559a2ad819082acb1d1f64feb7` |
| [verify.py](https://raw.githubusercontent.com/suiyuebaobao/XrayC/587bf7392c5e6796ce4fef4aee845ab27cee4f57/scripts/panel/verify.py) | SHA-256 `26808b93404cf46508bc764549393fb17c61282d1347d5c0297b1ee45dbee229` |
| 引导程序 `1.0.0` | 18,100 字节，SHA-256 `fb2f7b90f7843c7667d2574c25c0ffafb9c3a25b7db9f6e4bc779f45100c5228` |
| 签名 | RSA 3072、PKCS#1 v1.5、SHA-256，清单原始字节的分离式签名 |

本地交接副本在 `deploy/artifacts/panel/trust-2026.12.29/`，包含 `xrayc-panel-release.pem`、`verify.py`、`trust.json`。原正式公钥和验签器与上一版相同。商店先通过可信发布渠道锁定引导程序的摘要，再核对实际下载与签名清单内 `light_bootstrap`。同站的 `.sha256` 便于检查传输完整性，不能单独建立信任。候选密钥不能用于正式版本。

## 3. 七个 HTTPS 直达文件

每个文件名都链接到正式版本目录中的原始文件。只使用 HTTPS 直达源，禁止跟随重定向。原校验列表保持四条记录，分别覆盖清单、签名和双架构离线包。单独的引导程序校验文件与签名清单中的引导程序摘要一致。

| 文件与直达 URL | 字节 | SHA-256 |
| --- | ---: | --- |
| [xrayc-panel-light.pyz](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel-light.pyz) | 18,100 | `fb2f7b90f7843c7667d2574c25c0ffafb9c3a25b7db9f6e4bc779f45100c5228` |
| [xrayc-panel-light.sha256](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel-light.sha256) | 88 | `ccabfb06428e0c569bde9e090616773b648564cf0f6e22e9419138fed5bd7f0e` |
| [xrayc-panel-linux-amd64.tar.gz](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel-linux-amd64.tar.gz) | 211,540,109 | `a692bb6e651f57e11982ead9efaf474198e3b43d86e7b5dbdc91053f257645fe` |
| [xrayc-panel-linux-arm64.tar.gz](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel-linux-arm64.tar.gz) | 206,844,337 | `fe5729a528248202fb7fa03ffa650729b7db8431e00be23e311353aa2ebb68b6` |
| [xrayc-panel-manifest.json](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel-manifest.json) | 97,798 | `2e5b0b47fc21bf2f4862ba09273297d5a84e2e8f02d78587071237039df1fb64` |
| [xrayc-panel-manifest.json.sig](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel-manifest.json.sig) | 384 | `d6d04cb0c04ca5b19ca614595a9bbc0fce4b20856c596e3cf5965c82fb5ff245` |
| [xrayc-panel.sha256](https://suiyuebaobao.github.io/XrayC/2026.12.29/xrayc-panel.sha256) | 382 | `ae60312876e30c3b72034a618d9f9249327188060a0fedb3180666f03d875a7a` |

## 4. 正式镜像

仓库前缀 `ghcr.io/suiyuebaobao/xrayc`，API 与 Worker 共用 app。以下六项来自 GHCR 的固定标签响应，均经单独匿名读取，核对平台及配置。安装时从已验证的归档加载镜像，不要求 GitHub 登录或 registry 凭据。

| 固定引用 | 平台 | registry_digest |
| --- | --- | --- |
| `ghcr.io/suiyuebaobao/xrayc/panel-app:2026.12.29-amd64` | linux/amd64 | `sha256:d100c30cdfedf5877c8f541b229e4780b39e56388e795116f3c90c98d2bf6518` |
| `ghcr.io/suiyuebaobao/xrayc/panel-postgres:2026.12.29-amd64` | linux/amd64 | `sha256:a21b89cba8b1d2fde2c32d6bf5b50d540ab370ac05e93dfc63ad36a8893341ae` |
| `ghcr.io/suiyuebaobao/xrayc/panel-web:2026.12.29-amd64` | linux/amd64 | `sha256:d7e80ed620aa1e0148fc81ca64c8f520efcba7ee9d3da60f2b7b4ca04b4ce307` |
| `ghcr.io/suiyuebaobao/xrayc/panel-app:2026.12.29-arm64` | linux/arm64 | `sha256:3f9fcb870486d5a41a0bbc033302c574cd9717483c62d5b1c165f7d99197a990` |
| `ghcr.io/suiyuebaobao/xrayc/panel-postgres:2026.12.29-arm64` | linux/arm64 | `sha256:0c39272ad29a6727398a3544a91ccdcc54752fd9224c56c9554638a8c02b8fac` |
| `ghcr.io/suiyuebaobao/xrayc/panel-web:2026.12.29-arm64` | linux/arm64 | `sha256:a19c82ce914820feccea2d0f660e00fa82cc65cdf4feeea0ee90c895599d1f7e` |

## 5. 正式来源实测

| 本次实际传输 | Linux AMD64 | Linux ARM64 |
| --- | ---: | ---: |
| 完整包大小 | 211,540,109 B（201.74 MiB） | 206,844,337 B（197.26 MiB） |
| 无缓存轻量安装 | 211,601,764 B（201.80 MiB） | 206,905,555 B（197.32 MiB） |
| 从 2026.12.28 升级 | 10,405,553 B（9.92 MiB） | 9,885,556 B（9.43 MiB） |
| 缓存齐全安装或同版重装 | 98,564 B（96.25 KiB） | 98,564 B（96.25 KiB） |

两个架构均命中 23/25 层。对比完整压缩包，AMD64 减少 95.08%，ARM64 减少 95.22%。数字包含该次请求的元数据，不含单独的计划查询、安装器文件、协议头及 TLS。变动以层为单位。每次发布先查询真实缺口，缓存为空时仍要获得全部依赖。

[验收记录](../测试/2026-12-28-轻量正式来源验收.md)包含原账号登录、数据和日志、同机实例、完整离线包对照及浏览器验收。AMD64 为 QEMU 模拟，ARM64 使用硬件虚拟化。未做实体 AMD64 压力测试或生产升级。

## 6. 兼容与回滚

- Linux AMD64 或 ARM64，root、Python ≥ 3.10、OpenSSL、GNU tar、Docker Engine ≥ 28（含 docker-init）、Compose ≥ 2.20。至少 1 GiB 内存、4 GiB 可用磁盘。另按实际规模为临时归档、镜像、日志、冷备及两份数据留出空间。默认仅在宿主环回开放 Web。PostgreSQL 16.16、Caddy 2.11.9，迁移编号 `202610060003`。
- 下载、校验与 `prepare` 可以在服务运行时完成。升级仍需安排维护窗口，先归档 Docker 尚可读取的脱敏事件，再停机冷备、迁移并做健康检查。预检失败不得强停。回退须恢复同一实例中相匹配的应用和数据库快照，快照之后的更改会丢失。以 `rolled_back=true` 和旧版本恢复健康为准，未完成的事务按[运维手册](../部署/应用商店面板运维.md)执行 `recover`。
- [2026.12.28 历史交接](./C-SSH应用商店正式发布交接-2026.12.28.md)的五份文件、原签名与下载路径保留。后续使用独立版本号并先核对站点容量。版本托管与回查见[GitHub 面板交付](../部署/GitHub面板交付.md)。

[正式 Release](https://github.com/suiyuebaobao/XrayC/releases/tag/panel-2026.12.29) · [映像推送与回查](https://github.com/suiyuebaobao/XrayC/actions/runs/52205330335) · [Pages 部署](https://github.com/suiyuebaobao/XrayC/actions/runs/52205853999) · [发布提交](https://github.com/suiyuebaobao/XrayC/commit/587bf7392c5e6796ce4fef4aee845ab27cee4f57)
