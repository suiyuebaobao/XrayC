# GitHub 面板交付

适用仓库为 `suiyuebaobao/XrayC`，产品为 `xrayc`，合同版本为整数 1。以下说明发布流程。实际发布状态、下载地址、签名身份和正式来源验收结果以[正式发布交接](../交接/C-SSH应用商店正式发布交接.md)为准。

| 版本 | 正式版本目录 | 发布策略 |
| --- | --- | --- |
| `2026.12.28` | `https://suiyuebaobao.github.io/XrayC/2026.12.28/` | 保留已发布的五份原文件、旧版签名和下载地址，不补签、不覆盖。 |
| `2026.12.29` | `https://suiyuebaobao.github.io/XrayC/2026.12.29/` | 七份文件。保留双架构完整包、清单、签名、摘要列表，新增 `xrayc-panel-light.pyz` 1.0.0 和 `xrayc-panel-light.sha256`。 |
| `2026.12.30` | `https://suiyuebaobao.github.io/XrayC-Downloads/2026.12.30/` | 主仓库保存面板七件套及独立节点发行记录，新下载站按受审索引重建。 |

## 交付边界

- 新版本镜像使用 `ghcr.io/suiyuebaobao/xrayc/panel-{app,web,postgres}:2026.12.30-{amd64,arm64}` 六个固定标签。工作流只使用当次 GitHub Actions 的短效令牌和当前仓库的包权限，正式签名私钥永远留在签名机。
- GitHub Pages 提供项目域名。GitHub Releases 用于发布方传递与保存制品。其资产接口可能返回 302，不能直接填入要求无跳转的 `artifact_urls`。
- 终端从 Pages 取得离线包或经过验证的分层内容，无需 GitHub 账号、Docker Hub 账号或拉取令牌。仓库可见性变更须另行授权。历史版本 `2026.12.28` 在发布后完成六个标签的匿名回查，该记录只适用于对应版本。
- 发布范围仅限本项目。不得上传源码工作区、实例目录、数据库、运行日志、密钥、测试账号、Docker 客户端配置或私有签名材料。先确认仓库与 Pages 没有其他用途。遇到原有站点、同名异内容的标签、制品、版本或无法确认归属时停止。
- 本项目对所有版本文件的总大小设 990,000,000 字节预检上限，给站点索引预留空间。分层下载减少客户端传输量，每个版本仍需保存两份完整离线包。超过额度前安排独立的版本归档站点或稳定对象存储，不删除已上线版本。站点配额见 [GitHub Pages 用量限制](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)。

## 双站点版本管理

原站 `XrayC` 继续保留 `deploy/panel-github/archive.json` 中的 2026.12.28 和 2026.12.29。专用项目站 [XrayC-Downloads](https://github.com/suiyuebaobao/XrayC-Downloads) 使用 [versions.json](https://github.com/suiyuebaobao/XrayC-Downloads/blob/main/versions.json) 固定主仓库面板与接入程序的数字 Release ID。新签名清单绑定其精确版本路径。`pages_root` 仅允许两个预先批准的站点，主仓库旧站工作流拒绝专用站的版本。

## 发布顺序

1. 仅在获准后将审核过的 `.github/workflows/xrayc-panel.yml`、`scripts/panel/` 和 `deploy/panel-github/` 送至目标仓库主分支。项目 Pages 发布方式选择 GitHub Actions，保留默认 HTTPS 域名。工作流没有 push 或 pull_request 自动触发器。
2. 核对 `deploy/panel-github/2026.12.30.json` 锁定的四个构建输入摘要、签名公钥、验证器及指纹。`light_bootstrap` 另行锁定引导程序的版本、字节数和 SHA-256，三项必须与正式签名清单一致。将两个架构的 `images.tar` 与 `images.json` 分别以 `amd64-images.tar`、`amd64-images.json`、`arm64-images.tar`、`arm64-images.json` 四个名称上传至 `panel-input-2026.12.30` 专用草稿，不能公开这个草稿。文件通过 Release 资产传递，不放入 Git 历史。
3. 调用手动工作流 `images` 阶段，传入版本和对应草稿数字 ID。检查全部输入字节与架构，保留 OCI 原始描述符和证明。检查六个目标标签，已存在且不同则拒绝，同内容允许恢复。完成后读回真实仓库记录。作业只输出 `registry-proof` 小型回执，不上传私钥或登录数据。若 GitHub 无权读取草稿、推送或回查，不得跳过检查。
4. 在签名机核对 Actions 仓库、运行 ID、提交和操作者。将本次回执下载到独立目录，保留 `amd64/` 和 `arm64/` 结构，使用下列离线命令核对并还原正式打包输入。所有目录为新目录，不能覆盖历史制品。

```sh
python3 -B scripts/panel/github_delivery.py join --version 2026.12.30 \
  --input "$IMAGE_DIR" \
  --receipts "$RECEIPTS" --output "$REGISTRY_VERIFIED_INPUT"
```

5. 按[面板交付清单](面板交付清单.md)在签名机用 `make package-panel-release` 生成正式签名清单、完整离线包、轻量引导程序和校验材料。指定 `PANEL_VERSION=2026.12.30`、`PANEL_BOOTSTRAP_VERSION=1.0.0`、批准的发布日、正式 Pages 版本目录及已核验输入。两架构均以 `--require-published` 验签。将七份文件上传至单独的 `panel-2026.12.30` 版本记录，不得混入原始镜像、测试附件或私钥。
6. 接入程序使用独立的 `access-<版本>` Release，先验证双架构容器和内部制品，再签署 `xrayc-access-manifest.json` 并核验归档。确认两份发布记录中所有文件名、大小和摘要后公开，保留原推荐版本。将 ID 加入下载站 `versions.json`，固定对应的 XrayC 校验代码提交，手动调度 `deliver.yml`。只读作业逐版本检查历史索引、签名、层区间、完整包和节点包；超过站点容量限制或旧版本不一致时阻断。签名私钥不进入工作流。不得在原站删除旧版本来腾出空间。
7. 从正式来源匿名获取新版七份原始文件，完整请求须返回 HTTP 200，无登录、重定向或内容转换。两份压缩包的指定字节区间须返回 HTTP 206 和精确的 `Content-Range`。从两台隔离 Linux 客体按[轻量安装与增量更新](../交接/C-SSH轻量安装与增量更新.md)验证实际安装、原版升级、完整离线包和本地复用。复核旧版下载及版本索引，保留正式 Release，在 `archive.json` 追加新记录。将实测结果和限制写入[正式发布交接](../交接/C-SSH应用商店正式发布交接.md)，由 C-SSH 决定商店启用时间。

8. 分别从正式源下载两个架构的接入包并在隔离容器验收。验收结束才将新面板设为最新版本，并把记录与回执摘要写入交接文件。

## 核验依据

[容器仓库身份和可见性](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)、[Pages 项目网址](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)、[Pages 自定义工作流](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)、[Release 资产返回行为](https://docs.github.com/en/rest/releases/assets)、[Git 单文件上限](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github)。
