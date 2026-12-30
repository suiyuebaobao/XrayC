# C-SSH 应用商店正式发布交接

**XrayC Panel 2026.12.30 已于 2026-12-30（UTC）发布。** 产品 `xrayc`，合同版本为整数 `1`，清单 `publication=published`。面板与接入程序分别交付。C-SSH 本次更新面板条目时，保持已有实例名、目录、凭据和原有节点不变。

## 1. 交接动作

1. 将目标版本固定为 `2026.12.30`，正式 HTTPS 根目录更新为 **`https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/`**。新增对这个精确目录的许可。主机名不变，路径已从 `/XrayC/` 变为 `/XrayC-Downloads/`。保留历史版本的旧路径。禁止用 Release 附件的跳转地址替代直接下载源。
2. 通过独立信任渠道固定下表的公钥、指纹、验证器和引导程序摘要。可复用既有 `2026.12.29` 所用的公钥、`verify.py` 与 `1.0.0` 引导程序。校验实际文件后再执行。
3. 默认先 `plan` 并显示下载量。新装用 `install`，原版 `2026.12.29` 用 `upgrade`，沿用原实例名和根目录。支持 `--max-download` 及提前 `prepare`。完整离线包沿用 `verify.py --require-published` 或显式 `--mode full`。缺少分层信息、网络中断、超过预算或验证失败时不能自动改下完整包。详见[接入命令与返回结构](./C-SSH轻量安装与增量更新.md)。
4. 只在 `ok=true`、`state=running`、`healthy=true` 且实例与版本匹配后显示可用。首次安装仅当 `claim_available=true` 才领取初始凭据，按原流程加密保管。升级不重置首密。XrayC 未改动 C-SSH 代码，商店配置切换和客户端点击验收由 C-SSH 完成。

## 2. 本版变更

面板包含 M0 至 M7 的控制面、数据库、Worker 与 Web 改动。新增定向订阅读取、集合式分配、事务遥测、批量出口、域名切换与告警推播，更新简易模式、线路诊断和用户订阅操作。P0 安全提交、恢复机制和周期自检在独立 Agent 包中生效。告警默认关闭，支付渠道维持原状。

| 材料 | 独立固定值 |
| --- | --- |
| [签名公钥 PEM](https://raw.githubusercontent.com/suiyuebaobao/XrayC/a6ef6dd04acd3cdb88c2deb4aa87b0e60894ff18/deploy/panel-github/release-2026.12.30.pem) | `deploy/panel-github/release-2026.12.30.pem` |
| SPKI DER SHA-256 | `sha256:42b96e0a5ba389e91f9ca903a065a188231d89559a2ad819082acb1d1f64feb7` |
| [原版 verify.py](https://raw.githubusercontent.com/suiyuebaobao/XrayC/a6ef6dd04acd3cdb88c2deb4aa87b0e60894ff18/scripts/panel/verify.py) | SHA-256 `26808b93404cf46508bc764549393fb17c61282d1347d5c0297b1ee45dbee229` |
| 引导程序 `1.0.0` | 18,100 字节，SHA-256 `fb2f7b90f7843c7667d2574c25c0ffafb9c3a25b7db9f6e4bc779f45100c5228` |
| [版本固定策略](https://raw.githubusercontent.com/suiyuebaobao/XrayC/a6ef6dd04acd3cdb88c2deb4aa87b0e60894ff18/deploy/panel-github/2026.12.30.json) | 源码提交 [`727034344dfd`](https://github.com/suiyuebaobao/XrayC/commit/727034344dfdb33869f03b3293e4cb4eb28403d6)，交付提交 [`a6ef6dd04acd`](https://github.com/suiyuebaobao/XrayC/commit/a6ef6dd04acd3cdb88c2deb4aa87b0e60894ff18) |
| 签名 | RSA 3072、PKCS#1 v1.5、SHA-256，按清单原始字节验证分离式签名 |

本地信任材料位于 `deploy/artifacts/panel/trust-2026.12.30/`，包含 `xrayc-panel-release.pem`、`verify.py` 和 `trust.json`。私钥未交付。不能单独使用同站下载的摘要文件建立信任。

## 3. 面板七份文件

以下文件名均链接到正式 HTTPS 原始文件。完整离线安装只需一个架构的完整包、清单、签名、`xrayc-panel.sha256` 和独立信任材料。不需要 GitHub 登录、源码或自行编译。

| 面板文件与直达 URL | 字节 | SHA-256 |
| --- | ---: | --- |
| [xrayc-panel-manifest.json](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-manifest.json) | 99,493 | `d5cbcda7868939b701a2b5ddf80845c3ed5dc00a7b8ecb23d69eb47bb68dfbed` |
| [xrayc-panel-manifest.json.sig](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-manifest.json.sig) | 384 | `e836b8699cb419e2543728ce2d8921093924adec9af4ba7477ff9250b106a8bc` |
| [xrayc-panel.sha256](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel.sha256) | 382 | `6f89d65549bb2e3c7520cb8297020d06be6b4a79c68d81137423e85ebc194b1b` |
| [xrayc-panel-light.pyz](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-light.pyz) | 18,100 | `fb2f7b90f7843c7667d2574c25c0ffafb9c3a25b7db9f6e4bc779f45100c5228` |
| [xrayc-panel-light.sha256](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-light.sha256) | 88 | `ccabfb06428e0c569bde9e090616773b648564cf0f6e22e9419138fed5bd7f0e` |
| [xrayc-panel-linux-amd64.tar.gz](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-linux-amd64.tar.gz) | 212,398,374 | `f72d5e37f63dae2c70dcded0d42f43801a0286c4980a7cfd8f31f2e7f35428b1` |
| [xrayc-panel-linux-arm64.tar.gz](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-linux-arm64.tar.gz) | 207,672,161 | `0aa530b2f1f0e3ba9dd463e261c6b97f7b25a0e2b783077f7b109d174ffef91c` |

## 4. 面板镜像仓库

正式仓库前缀 `ghcr.io/suiyuebaobao/xrayc`。API 与 Worker 共用 app。下列六个固定标签已由发布作业读回，另用匿名请求核对真实仓库清单与平台配置。目标机从验签内容载入镜像，无需仓库凭据。

| 固定引用 | 架构 | registry_digest |
| --- | --- | --- |
| `ghcr.io/suiyuebaobao/xrayc/panel-app:2026.12.30-amd64` | linux/amd64 | `sha256:44eca6ba34f1b88c3a426c8056556584e83fbb4245eff7eb0b050a490c5aff17` |
| `ghcr.io/suiyuebaobao/xrayc/panel-postgres:2026.12.30-amd64` | linux/amd64 | `sha256:a21b89cba8b1d2fde2c32d6bf5b50d540ab370ac05e93dfc63ad36a8893341ae` |
| `ghcr.io/suiyuebaobao/xrayc/panel-web:2026.12.30-amd64` | linux/amd64 | `sha256:89f5d36ae15ff3a55512888d5a8ec932c54aa905cdf16f2413617a79107b1a53` |
| `ghcr.io/suiyuebaobao/xrayc/panel-app:2026.12.30-arm64` | linux/arm64 | `sha256:ca2e0c60221fb18d72e14eaeb8f6d368b75ab8ba4bc980965cbced3a6dfe2ef4` |
| `ghcr.io/suiyuebaobao/xrayc/panel-postgres:2026.12.30-arm64` | linux/arm64 | `sha256:0c39272ad29a6727398a3544a91ccdcc54752fd9224c56c9554638a8c02b8fac` |
| `ghcr.io/suiyuebaobao/xrayc/panel-web:2026.12.30-arm64` | linux/arm64 | `sha256:73383989b47b76312f307ae60a54a2eddd83342a52ae135a9cc3b8716dda8b6a` |

## 5. 正式来源验收

| 传输场景 | Linux AMD64 | Linux ARM64 |
| --- | ---: | ---: |
| 完整离线包文件 | 212,398,374 B（202.56 MiB） | 207,672,161 B（198.05 MiB） |
| 无缓存轻量安装 | 212,459,985 B（202.62 MiB） | 207,734,213 B（198.11 MiB） |
| 由 2026.12.29 增量升级 | 11,314,955 B（10.79 MiB） | 10,765,399 B（10.27 MiB） |
| 已有全部层或同版重新安装 | 100,259 B | 100,259 B |

每个架构复用 21/25 层。新增迁移、安装脚本、API 与 Worker、Web 共四个变更层。相较完整压缩包，AMD64 节省 94.67%，ARM64 节省 94.82%。一次在线操作的统计包含清单、签名和校验列表，不含独立的 `plan`、引导程序、HTTP 头和 TLS 开销。无缓存首装仍需全部依赖，实际更新量按本机预估值确定。

两个架构均从正式地址完成安装、升级、重复安装、完整包验签、九个文件逐字节比较及浏览器登录。原管理员、SQL 标记、旧目录及各 640 条测试事件保留。详见[双架构实测](../测试/2026-12-30-正式下载源双架构验收.md)。AMD64 通过 QEMU 全系统模拟，ARM64 使用硬件虚拟化。

## 6. 接入节点的独立交付

[接入节点 Release](https://github.com/suiyuebaobao/XrayC/releases/tag/access-2026.12.30) 单独包含 Linux 对应架构的 access-agent、Xray-core 26.5.9、部署脚本和四项内部制品。节点下载根目录 `https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/access/`。使用同一固定公钥先验签节点清单，核对 `product_id=xrayc-access`、`contract_version=v2-docker-artifacts`、`publication=published`、版本、架构、长度和摘要，再解包。以下文件不参与面板的七件套校验。

| 节点文件与直达 URL | 字节 | SHA-256 |
| --- | ---: | --- |
| [xrayc-access-manifest.json](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/access/xrayc-access-manifest.json) | 1,668 | `b3f9ef07363a9505d5f5c664b59193a004ea09b3913b2ad8334741c60d9419e2` |
| [xrayc-access-manifest.json.sig](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/access/xrayc-access-manifest.json.sig) | 384 | `f0a9d618ab77270080a6453fe970c4879387d2d7462f496ecbdebcbdf59398f1` |
| [xrayc-access-linux-amd64.tar.gz](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/access/xrayc-access-linux-amd64.tar.gz) | 73,212,049 | `4c3237a0ff861dedf2277bdb320d96a4a27acf3b6f7990c093ef0f8ea1d4d8e8` |
| [xrayc-access-linux-arm64.tar.gz](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/access/xrayc-access-linux-arm64.tar.gz) | 71,237,065 | `b0e37f737993d7c5cd12ef23303c0b82ae6b31ce046c022e61d59b9a44358829` |

节点包可离线准备镜像，实际注册仍需有效控制面与获授权的制品服务。按架构分别托管包内 `artifacts/` 四件套，禁止向公网下载站发送控制面凭据。参考[节点部署指南](../接入代理/部署指南.md)及[恢复流程](../接入代理/配置安全提交.md)。面板升级不会自动替换用户正在使用的 Agent 或 Xray。

## 7. 依赖、密钥和回滚

- Linux AMD64 或 ARM64，root、Python ≥ 3.10、OpenSSL、GNU tar、Docker Engine ≥ 28（含 docker-init）、Compose ≥ 2.20。至少 1 GiB 内存、4 GiB 可用磁盘。暂存、历史镜像、日志及两份数据库副本按实际规模另留空间。Web 默认仅监听环回端口。PostgreSQL 16.16、Caddy 2.11.9。
- 迁移编号 `202612300001`。新装或首次升级到本版时由控制器管理 `data/secrets/ops-key`，权限 0400，仅供该实例 API 和 Worker 只读挂载。不同实例密钥独立，同版重装不更换。冷备包含密钥，单独备份数据库时须另外保存匹配密钥。见[告警与运维密钥](../运维手册/告警与运维密钥.md)。
- 下载和预取不要求停机。实际切换仍需维护窗口。先完成日志归档和冷备，预检失败不得强停。回退使用同一实例、同架构、应用版本与匹配的数据库快照。明确核对 `rolled_back=true` 和健康状态，未完成事务按[面板运维](../部署/应用商店面板运维.md)执行 `recover`。还原到早期快照会舍弃快照之后的更改。
- 旧地址仍保留 [2026.12.29](./C-SSH应用商店正式发布交接-2026.12.29.md) 与 [2026.12.28](./C-SSH应用商店正式发布交接-2026.12.28.md)。本次实测升级起点为 2026.12.29，未对生产用户执行任何升级。

[面板正式 Release](https://github.com/suiyuebaobao/XrayC/releases/tag/panel-2026.12.30) · [映像推送及回查](https://github.com/suiyuebaobao/XrayC/actions/runs/52710675465) · [下载站部署](https://github.com/suiyuebaobao/XrayC-Downloads/actions/runs/52711565060) · [下载站版本索引](https://github.com/suiyuebaobao/XrayC-Downloads/blob/main/versions.json)
