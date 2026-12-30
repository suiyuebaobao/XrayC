# C-SSH 轻量安装与增量更新

**2026.12.30 已发布。** 商店需新增精确来源 `https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/`，继续信任原版 `2026.12.29` 的独立公钥、验证器与引导程序 `1.0.0`。两版旧 URL 均保留。下载文件及指纹以[正式发布交接](./C-SSH应用商店正式发布交接.md)为准。本页只处理面板，接入程序按独立流程操作。

## 1. 商店如何选择

| 场景 | 操作 |
| --- | --- |
| 新装支持分层的版本 | 用 `plan` 预估流量，再用 `install`。默认尽可能复用本机已有层。 |
| 已有面板升级 | 指定现有实例、原根目录和目标版本。先 `plan`，经维护窗口确认后 `upgrade`。无需逐级升级来获得差分文件。 |
| 只想把新包准备好 | `prepare --dest <新目录>` 只做下载、重组和验证。准备好后可在维护窗口直接调用该目录的 `panelctl.py upgrade`。 |
| 离线环境或目标版本没有索引 | 显式选择 `--mode full`，使用原 [完整验签与安装流程](../部署/面板交付清单.md)。不要在未征得使用者同意时改用整包。 |

建议商店默认先显示预计下载量、复用层数和目标版本。全新主机没有缓存仍需要完整运行依赖。增量以 OCI 层为单位，一个文件变动可能需要重取所在的整层。若所有层都相同，只需读取新的清单、签名和校验列表。

## 2. 独立信任与引导程序

[引导程序 1.0.0](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-light.pyz) 适用于 Linux AMD64 和 ARM64，18,100 字节，SHA-256 为 `fb2f7b90f7843c7667d2574c25c0ffafb9c3a25b7db9f6e4bc779f45100c5228`。下载后核对独立固定的摘要及已验签清单内的 `light_bootstrap`。另有[校验文件](https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/xrayc-panel-light.sha256)供传输检查。发行方可用 `make panel-light PANEL_VERSION=1.0.0` 生成，分发时只使用此版本受信的实际字节。

- 商店应在独立信任渠道固定实际分发的引导程序摘要、正式公钥、SPKI 指纹、目标版本和 HTTPS 版本目录。在目标主机执行前核对引导程序摘要，禁止从待安装包中提取程序或信任材料作为验签依据。
- `.pyz` 仅含入口、原版 `verify.py` 和轻量传输、缓存模块。强制使用正式版本、固定公钥指纹和 `publication=published`，拒绝候选。原版验签器和已发布版本的信任材料保持不变。
- 目标为 Linux，Python ≥ 3.10、OpenSSL、GNU tar、带 docker-init 的本机 Docker Engine ≥ 28、Compose ≥ 2.20。安装与升级使用 root。目标机无需源码、编译器及镜像仓库账号。内存、磁盘、回环端口和网关约束沿用[面板运维](../部署/应用商店面板运维.md)。
- 请为暂存目录另留未压缩归档、解包文件与缓存导出的空间。冷备份、旧版归档和日志归档仍占用本机磁盘。可将 `TMPDIR` 指向 root 独占的本地目录。

## 3. 调用示例

以下是受控 Linux 主机上的 Bash 示例。由商店传入已固定的 `BOOT`、`PUB`、`KEY_ID`、`VERSION`、`SOURCE` 和实例名 `INSTANCE`。`SOURCE` 是该版本的 HTTPS 目录。以下操作按实际场景选用。

```bash
VERSION=2026.12.30
SOURCE=https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/
KEY_ID=sha256:42b96e0a5ba389e91f9ca903a065a188231d89559a2ad819082acb1d1f64feb7
# BOOT、PUB 是未经其他用户写入的独立受信文件，INSTANCE 是选定实例
printf '%s  %s\n' 'fb2f7b90f7843c7667d2574c25c0ffafb9c3a25b7db9f6e4bc779f45100c5228' "$BOOT" | sha256sum --check - || exit 1
common=(--public-key "$PUB" --key-id "$KEY_ID" --require-published --version "$VERSION")
target=(--source "$SOURCE" --instance "$INSTANCE" "${common[@]}")
python3 -I -B "$BOOT" plan "${target[@]}"
```

为避免使用者确认之后因缓存变化而超出预算，可将确认的 `transfer.planned_download_bytes` 作为 `BUDGET`。首次安装可附 `--port` 和 `--public-url`，既有实例升级沿用原配置。使用自定义实例根目录时，为每次操作指定相同的 `--root`。

```bash
# 新装
python3 -I -B "$BOOT" install "${target[@]}" --max-download "$BUDGET"
# 或升级已有实例
python3 -I -B "$BOOT" upgrade "${target[@]}" --max-download "$BUDGET"
# 或仅预取到不存在的新目录，父目录须已存在
python3 -I -B "$BOOT" prepare "${target[@]}" --dest "$DEST" --max-download "$BUDGET"
```

完整离线包用法如下。`OFFLINE` 中需有原始清单、签名、校验列表和本机架构压缩包。独立公钥必须在包目录之外。

```bash
python3 -I -B "$BOOT" install --mode full --source "$OFFLINE" \
  --instance "$INSTANCE" "${common[@]}"
```

- `plan` 只验证清单并计算缺口，不请求压缩包，不调用面板控制器。返回 `verified=false` 表示尚未完成整份有效载荷验证。`prepare` 在校验成功后才创建最终目录并返回 `verified=true`。
- `transfer` 包含 `total_layers`、`reused_layers`、`reused_by`、`needed_layers`、`downloaded_layers`、`metadata_bytes`、`planned_download_bytes`、`download_bytes` 和 `full_package_bytes`。计量为一次操作的制品正文，不含 HTTP/TLS 开销。单独执行的 `plan` 会另读一次元数据。`--max-download` 在读取元数据后、请求层之前检查，显式完整模式不用该参数。
- 只有安装或升级返回 `ok=true`、`state=running`、`healthy=true`，并且版本与实例匹配，才显示可用。后续 `status`、`claim`、备份、恢复和保留数据卸载调用实例内已验证版本的 `panelctl.py`，沿用[合同 1 运维流程](../部署/应用商店面板运维.md)。不得通过日志输出首密。

## 4. 缓存、验证和恢复

从 2026.12.29 首次升级时会安装新的数据库迁移和实例级运维密钥。API、Worker 应只读挂载同一文件，后续同版安装不轮换密钥。冷备和独立数据库备份的差异见[运维说明](../运维手册/告警与运维密钥.md)。

1. 按当前实例、该实例保留的其他版本、显式 `--seed /绝对路径/images.tar`、本地 Docker 的顺序查找层。不遍历其他实例。Linux root 有本地 Docker socket 时默认复用匹配的镜像，可用 `--no-docker-cache` 关闭。不会执行镜像拉取或清理。每一层都须符合新签名清单中的大小和摘要。
2. 只向清单内同源、同版本、同架构的完整压缩包请求缺失的字节区间。要求 `206` 和精确的 `Content-Range`，拒绝重定向、二次压缩、错位及整包响应。下载层独立解码并核对摘要。清单签名保护控制文件和索引，重组后再校验完整 `images.tar`。原整包模式继续校验整个压缩包。
3. 无索引返回 `light_index_unavailable`，超预算返回 `download_limit_exceeded`。区间不受支持、截断、摘要不符或缓存路径不安全均停止，不自动下载整包。传输或校验失败不会调用 `panelctl`。重试可复用已有归档；尚未重组成归档的临时片段不会跨进程保留。
4. 下载和校验不要求停机。实际升级仍由既有控制器在维护窗口完成日志归档、冷备、迁移和健康检查。`upgrade_rolled_back` 须核对 `rolled_back=true` 和原版本，`recovery_required` 须先按事务记录恢复。保留业务库、凭据、旧版目录、备份和日志。具体边界见[双架构实测](../测试/2026-12-30-正式下载源双架构验收.md)。
