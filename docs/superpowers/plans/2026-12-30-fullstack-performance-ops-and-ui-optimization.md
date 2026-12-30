# XrayC V2 全棧性能、運維防封與傻瓜式 UI 一次性優化實現方案

> **執行模式**：一次性完整落地（後端熱路徑與併發優化 + 既有 P0 安全寫入收口 + 運維批量/診斷/防封接口 + 前端四大介面升級 + 文件與門禁同步）。
> **排除範圍**：本次**不涉及支付渠道**（`payment` / `alipay` / `epay` / `wechat` 保持現狀暫停口徑，不做改動）。

---

## 一、硬性架構邊界與門禁紅線（實作前必讀）

1. **最高依據與語言約束**：
   - 以 `开发方案.md`、`AGENTS.md` 與 `文档/架构/当前方案与运营闭环.md` 為準；若本方案新增公開接口或設定欄位，須同步更新 `开发方案.md`、`README.md`、`文档/说明.md`、相關接口/架構/前端/測試文檔及當日日報。
   - 後端 API、Worker、`access-agent`、核心領域邏輯與 Xray 配置編譯器保持 **100% Rust-only**；接入節點固定為單一 `xray-core` + `access-agent`。
2. **既有未提交改動保護（嚴禁回滾或覆蓋）**：
   - 當前工作區已存在 P0 `access-agent` 配置安全提交相關未提交檔案（`crates/access-agent/src/runtime/commit.rs`、`commit_files.rs`、`tests/commit_faults.rs`、`tests/commit_linux.rs`、`scripts/test-agent-commit-linux.sh` 及相關文檔修改）。必須在保留這些改動的基礎上整合與補測，不得 `git checkout` / `git reset` 清空工作區。
3. **源碼行數與註釋硬門禁（`scripts/check-source-file-length.sh`）**：
   - 所有受管源碼檔（`*.rs`、`*.ts`、`*.vue`、`*.js`、`*.sh`、`*.sql`）**硬上限 `<= 550` 行**（建議控制在 `<= 500` 行）。
   - 目前已貼近或超限的檔案：**`crates/db/src/tests/part31.rs`（570 行）、`crates/api/src/agent.rs`（555 行）、`frontend/src/views/UsersPage.vue`（554 行）、`frontend/src/views/AccessEntriesPage.vue`（551 行）、`frontend/src/views/MonitorCenterPage.vue`（551 行）**，以及接近上限的 `crates/db/src/store/load.rs`（545 行）。本次必須一併拆分收斂至 `<= 550` 行，新增功能一律拆入獨立子模組或子元件。
   - 每個新建或修改的 `.rs` 檔案**前 10 行內必須有中文模組級職責說明**。
4. **唯一訂閱與防舊詞彙回流門禁（`check-no-legacy.sh` / `check-docs-no-stale.sh`）**：
   - 系統唯一訂閱入口固定為 `GET /sub/{token}`，**僅輸出預設 Clash / mihomo YAML，繼續拒絕任何 legacy 查詢參數**，只暴露已授權中轉入口參數，絕不暴露真實出口地址、上游憑證或內部資源。
   - 嚴禁在代碼或文檔引入已廢棄術語（如舊雙內核名稱、舊端口限速詞彙、舊專屬線路或已移除客戶端設備接口）。
5. **環境安全邊界**：
   - 嚴禁在公開代碼、測試或文檔寫入真實伺服器 IP（僅允許 RFC 5737 示例段 `192.0.2.x` / `198.51.100.x` / `203.0.113.x` 與 `example.test`）、真實帳密、Token 或私鑰。
   - 未獲明確部署授權前，**不動線上生產環境與現有節點**；Linux / Docker 執行態驗證在隔離環境完成。

---

## 二、模組拆解與檔案清單總覽

| 模組 | 目標 | 主要涉及 / 新增檔案（均須 `<= 500` 行） |
|---|---|---|
| **M0** | 收口工作區 P0 安全寫入 + Agent 子進程自檢降頻 + 超限檔案瘦身 | `crates/access-agent/src/runtime.rs`、`crates/access-agent/src/runtime/commit*.rs`、超限 5 檔拆分 |
| **M1** | 消除 `/sub/:token`、`/api/user/subscription`、`/api/plans` 的 `load_store_data()` 全庫 16 表掃描 | `crates/db/src/store/plans.rs`、`crates/db/src/store/subscription_targeted.rs`（新建）、`crates/db/src/store/routing_read.rs`、`crates/db/src/store/subscription_read.rs`、`crates/api/src/public.rs` |
| **M2** | Dirty 心跳集合式批量 SQL + Singleflight、常態心跳寫入合併、流式下載安裝包、連線池配置、`rate_limit_buckets` 清理、Backlog 逐筆回執 | `crates/db/src/store/assignments_batch.rs`（新建）、`crates/db/src/store/heartbeat_config.rs`、`crates/db/src/store/agent_heartbeat_write.rs`（新建）、`crates/db/src/store/core.rs`、`crates/db/src/store/maintenance_jobs.rs`、`crates/api/src/agent.rs`、`crates/api/src/public.rs`、`crates/api/src/state.rs` |
| **M3** | 後端運維新能力：出口單事務批量入庫、節點備用域名一鍵原子切流、Worker 生產告警主動推播（Telegram / Webhook） | `crates/db/src/store/routing_exits_batch.rs`（新建）、`crates/api/src/admin_exits_batch.rs`（新建）、`crates/db/src/store/routing_domain_switch.rs`（新建）、`crates/api/src/admin_nodes.rs`、`crates/db/src/settings_json.rs`、`crates/worker/src/alerts.rs`（新建）、`crates/worker/src/main.rs`、`crates/api/src/operations.rs` |
| **M4** | 前端「簡易模式 2.0」：總覽直達、獨立圖示、6 步即時數量、斷鏈自動提醒與一鍵補齊、解除分組/套餐「只能追加」與倍率鎖定 | `frontend/src/layouts/navigation.ts`、`frontend/src/layouts/AppShell.vue`、`frontend/src/views/OverviewPage.vue`、`frontend/src/views/QuickSetupPage.vue`、`frontend/src/views/quick-setup/QuickPipelineBar.vue`（新建）、`frontend/src/views/quick-setup/operations.ts` |
| **M5** | 前端「出口管理」改版：多條分享連結/YAML 勾選批量入庫、免手填 JSON 結構化表單、修復 3 卡空缺 25% 與過時文案 | `frontend/src/views/shared/ExitProtocolFields.vue`（新建）、`frontend/src/views/line-pool/ExitCreateBatchDialog.vue`（新建）、`frontend/src/views/LinePoolPage.vue`、`frontend/src/views/shared/ExitEndpointEditorDialog.vue`、`frontend/src/views/quick-setup/QuickExitDialog.vue` |
| **M6** | 前端運維排障：線路詳情「6 步可見性診斷抽屜」、節點卡片備用域名一鍵切流 + 同 IP 備註去重 + CF DNS-01 文案與按鈕語義修復、告警推播設置 | `frontend/src/views/lines/LineDetailDiagnosticDrawer.vue`（新建）、`frontend/src/views/lines/lineDiagnostics.ts`（新建）、`frontend/src/views/LinesWorkspacePage.vue`、`frontend/src/views/access-lines/RelayNodeCard.vue`、`frontend/src/views/operations/OperationsAlertWebhookSection.vue`（新建） |
| **M7** | 前端「用戶中心」改版：啟用 `qrcode` 手機掃碼、`clash://` 一鍵導入、剩餘天數與高用量預警、0 節點原因提示、修復 3 欄統計卡對齊與配色統一、重型彈窗非同步載入 | `frontend/src/views/users/SubscriptionQrDialog.vue`（新建）、`frontend/src/views/SubscriptionPage.vue`、`AccessLinesPage.vue` / `QuickSetupPage.vue` / `UsersPage.vue`（`defineAsyncComponent`） |

---

## 三、分模組詳細規格與驗收點

### M0：工作區 P0 安全寫入收口、超限檔案瘦身與 Agent 子進程自檢降頻

1. **P0 配置安全提交收口**：
   - 保留並核對 `crates/access-agent/src/runtime/commit.rs`、`commit_files.rs` 及相關單測/Linux 故障注入測試，確保部分寫入、磁碟寫滿、Docker 單檔掛載 inode 保持與異常重啟恢復全部通過測試。
2. **`access-agent` 無變更心跳的子進程降頻**：
   - 現況：`crates/access-agent/src/runtime.rs` 每次 `heartbeat.tick()`（預設 15～30 秒）都會無條件調用 `limiter::ensure_limiter_shaping`（執行外部 `tc` 命令）以及 `collect_tls_certificates` / `execute_node_domains_sign`（遍歷域名跑 `x509 -checkend`）。
   - 改造：
     - 引入獨立週期計時（預設 `300` 秒，可由 `AGENT_SELF_CHECK_INTERVAL_SECONDS` 覆蓋，最小 `30` 秒）：
     - **啟動首輪、配置發生變更（`outcome.replace_active_config`）、收到顯式 `tls_renew_task`、`node_domains` 清單與上一輪不同、或內核 `connmark` 狀態剛恢復時**：立即執行限速自檢與證書狀態採集/按需簽發。
     - **配置與域名均未變化的常態心跳**：複用最近一次緩存的 `tls_certificates` 快照，僅在距上次自檢達 `300` 秒時才重新 fork `tc` 與 `x509` 子進程，既保留限速被外部拆掉的自癒能力，又消除每分鐘數十次無意義的子進程開銷。
3. **既有超限檔案拆分（確保 `check-source-file-length.sh` 零警告通過）**：
   - 將 `crates/db/src/tests/part31.rs`、`crates/api/src/agent.rs`、`frontend/src/views/UsersPage.vue`、`frontend/src/views/AccessEntriesPage.vue`、`frontend/src/views/MonitorCenterPage.vue` 各自拆出獨立子模組或局部元件，全部壓回 `<= 500` 行。

---

### M1：消除高頻讀路徑的 `load_store_data()` 全庫 16 表掃描

1. **公開套餐列表 `PgStore::list_plans`（`crates/db/src/store/plans.rs`）**：
   - 現況：直接調用 `self.load_store_data().await?`，導致訪客每次打開銷售首頁請求 `GET /api/plans` 都會全表讀取 `users`、`subscription_tokens`、`access_traffic_snapshots` 等 16 張表。
   - 改造：直接只查 `plans`（`WHERE enabled = TRUE AND is_deleted = FALSE`）與對應 `plan_line_groups`，組裝 `Vec<Plan>` 返回，排序口徑與原 `load_store_data` 內 `PlanRow` 完全一致。
2. **單用戶精準訂閱上下文裝載（新建 `crates/db/src/store/subscription_targeted.rs`）**：
   - 現況：`generate_subscription_yaml`（`routing_read.rs`）與 `user_subscription_json_for_user`（`subscription_read.rs`）均調用 `load_store_data_for_user_assignments(user_id)`，內部先跑全量 `load_store_data()` 把所有用戶和所有歷史流量計數快照載入記憶體。
   - 改造：
     - 新增 `load_store_data_for_single_user(&self, user_id: Uuid, token_filter: Option<&str>) -> Result<StoreData, DbError>`：
       - **用戶維度表**（`users`、`user_subscriptions`、`subscription_tokens`、`user_access_line_assignments`、`user_exit_assignments`）**嚴格加上 `WHERE user_id = $1`**，且**完全不查詢 `access_traffic_snapshots`**（訂閱生成與個人中心列表根本不使用流量快照基線表）。
       - **共享拓撲表**（`access_nodes`、`node_domains`、`exit_pools` + `exit_pool_members`、`local_exit_endpoints`、`access_lines`、`line_groups` + `rule_set_bindings` + `binding_nodes`、`plans` + `plan_line_groups`、`access_exit_probe_states`）：支援以資料庫當前拓撲版本指紋（例如 `SELECT COALESCE(SUM(config_revision), 0), COUNT(*), MAX(updated_at) ...` 或短 TTL 記憶體快取，任何後台拓撲寫入/探測狀態變更即自動失效）複用唯讀拓撲快照，克隆後填入該單一用戶的 5 張表記錄。
     - 保持 `generate_clash_yaml_with_options` 與 `user_subscription_json_for_user_with_probe_policy` 的輸入 `StoreData` 結構與輸出位元組 **100% 與原行為一致**（新增對照測試：同一組複雜種子數據下，`load_store_data_for_single_user` 與舊 `load_store_data_for_user_assignments` 產出的 YAML 與 JSON 逐欄位完全相等）。
3. **合併 `download_subscription` 重複設定查詢（`crates/api/src/public.rs`）**：
   - 現況：`download_subscription` 先調一次 `pg.subscription_settings_json().await`，再調 `pg.generate_subscription_yaml(&token).await`（內部又查一次 `subscription_settings_json()`），最後再查一次 `pg.subscription_userinfo_header(&token).await`。
   - 改造：在 `PgStore` 提供統一方法 `generate_subscription_bundle(&self, token: &str) -> Result<SubscriptionBundle, DbError>`，一次返回 `{ yaml, options, userinfo_header }`，減少重複 DB 查詢。

---

### M2：Dirty 心跳批量化 + Singleflight、常態心跳合併、流式下載與限流桶清理

1. **Dirty 心跳用戶分配集合式 SQL + 單飛鎖（新建 `crates/db/src/store/assignments_batch.rs`）**：
   - 現況：`refreshed_heartbeat_json`（`heartbeat_config.rs:81`）調用 `sync_assignments_for_active_users()`（`assignments_exit.rs:343`），對全站所有活躍 `user_ids` 在 Rust 迴圈中逐個執行 `sync_user_access_line_assignments(user_id)` 與 `sync_user_exit_assignments(user_id)`；當 N 台節點同時 dirty 心跳時會產生 `N × 活躍用戶數` 次串行事務風暴。
   - 改造：
     - 在 `PgStore` 內增加單飛協調鎖（例如 `Arc<tokio::sync::Mutex<...>>` 配合最近完成時的全局拓撲/用戶版本號）：當多台節點同一時刻觸發 `sync_assignments_for_active_users` 且期間無新變更時，只執行一輪同步，其餘並發心跳直接共享完成結果。
     - 將全站活躍用戶分配同步重寫為單事務集合式批量 SQL（批量清理失效/未授權分配 + `INSERT ... SELECT ... ON CONFLICT` 批量補齊缺漏分配），消除 Rust 層 `for user_id` N+1 往返；保留原單用戶函數並撰寫等價性集成測試，確保分配結果與故障切換（failover）語義不變。
2. **資料庫連線池參數化與超時保護（`crates/db/src/store/core.rs`）**：
   - `PgStore::connect` 支援讀取環境變數 `DATABASE_MAX_CONNECTIONS`（API 預設 `25`；Worker 在 `crates/worker/src/main.rs` 可讀 `WORKER_DATABASE_MAX_CONNECTIONS` 預設 `5`），並配置 `acquire_timeout(StdDuration::from_secs(10))` 與 `idle_timeout(Some(StdDuration::from_secs(300)))`。
3. **常態心跳寫入合併（新建 `crates/db/src/store/agent_heartbeat_write.rs`）**：
   - 將 `crates/api/src/agent.rs` 中 `agent_heartbeat` 的前 5 次串行 DB 調用（`require_agent_token` + `record_agent_versions` + `record_agent_tls_status` + `record_agent_kernel_and_reboot_status` + `record_node_runtime_metrics`）合併為單一事務方法 `pg.verify_and_record_heartbeat_telemetry(...)`，Token 不匹配直接返回未授權且不寫入任何狀態，成功則在同一次事務提交後調用 `heartbeat_json`。
4. **部署產物零拷貝流式下載與生產記憶體瘦身**：
   - `crates/api/src/public.rs`（`download_deploy_artifact`）：將阻塞式 `std::fs::read(&path)` 改為 `tokio::fs::File::open(&path).await`，讀取檔案大小寫入 `Content-Length`，並以分塊非同步流（`tokio_util::io::ReaderStream` 或手寫 `futures_util::stream::unfold` 64 KiB chunk，優先複用既有 `Cargo.lock` 已存在的依賴，避免無謂新增外部 crate）流式回傳 `Body::from_stream(...)`。
   - `crates/api/src/state.rs`（`AppState::with_pg`）：建立 PostgreSQL 模式 `AppState` 時使用空的 `MemoryStore::default()` 而非 `MemoryStore::seeded()`，避免生產容器白白駐留演示種子資料。
5. **Worker 定期清理 `rate_limit_buckets` 與流量 Backlog 批量回執**：
   - `crates/db/src/store/maintenance_jobs.rs`（`maintain_auth`）：新增 `DELETE FROM rate_limit_buckets WHERE updated_at <= now() - interval '1 day'`，利用既有 `idx_rate_limit_buckets_updated_at` 索引防止限流表無限膨脹。
   - `crates/api/src/agent.rs`（`agent_traffic` 的 `snapshots` 批量分支）：單筆快照若屬於可丟棄過期快照繼續跳過；若單批內前 K-1 筆已成功寫入而第 K 筆出現格式/校驗錯誤，在每筆快照獨立冪等的前提下，記錄失敗項錯誤明細並確保已入庫項不再因整批 422 被迫無休止重推（或將整批合法性預檢前置到任何寫庫之前，預檢全過再寫庫，杜絕半批入庫卻回 422）。**優先採用「全批結構與節點歸屬預檢前置 + 逐筆冪等入庫」**，完全保持現有 API 回應格式相容。

---

### M3：後端運維新接口 — 出口批量入庫、節點備用域名一鍵防封切流、Worker 主動告警推播

1. **出口線路單事務批量建立接口**：
   - 路由：`POST /api/admin/exit-endpoints/batch`（管理員權限 + 脫敏審計日誌）。
   - 請求體：`{ items: Vec<BatchExitEndpointItem> }`（單次上限 `1..=100` 條；每條包含 `resource_name`、`region_code`、`provider_name`、`ownership`（僅允許 `third_party` 或 `self_hosted` 普通上游，本機出口仍走既有 `local-exit-lines`）、`outbound_type`、`host`、`port`、`outbound_config`、`stream_config`、`probe_config`、`enabled`）。
   - 行為：在**單一 PostgreSQL 事務**中逐條執行與單條建立完全相同的地區/協議護欄（如香港禁 HY2、協議必填欄位校驗、敏感欄位加密/脫敏），全部通過則一次提交並返回 `{ created_count, endpoint_ids, resource_ids }`；任一條不合法則整批回滾並返回明確的「第 N 條（名稱）：具體錯誤原因」（HTTP 422）。
2. **節點備用域名一鍵防封切流接口**：
   - 路由：`POST /api/admin/access-nodes/:access_node_id/domains/switch`（管理員權限 + 脫敏審計日誌）。
   - 請求體：`{ from_domain_id: Uuid, to_domain_id: Uuid }`。
   - 行為（單一事務）：
     1. 校驗 `from_domain_id` 與 `to_domain_id` 均屬於 `access_node_id` 且不相同。
     2. 查出該節點下所有 `node_domain_id = from_domain_id` 的 `access_entries`，逐條對照目標域名的 `kind`（`direct` vs `cf`）執行既有 `protocol_guardrails` 校驗（例如若原入口為 HY2 或裸 TCP，目標域名為橙雲 `cf`，必須拒絕切換並給出清晰提示，絕不繞過協議護欄！）。
     3. 批量更新這些入口的 `node_domain_id = to_domain_id`，並同步更新其關聯 `access_lines` 的 `listen_host` / `server_name` 等派生連線欄位（與單條編輯入口換域名完全同口徑）。
     4. 將該節點 `config_revision` 遞增並標記 `config_dirty = TRUE`（`reason = "admin_switch_node_domain"`），返回 `{ switched_entry_count, switched_line_count, to_domain }`。下一輪心跳與訂閱拉取自動收斂至新域名。
3. **Worker 生產告警主動推播（Telegram / Webhook）**：
   - 設定擴展：在 `access_operations` 系統設置 JSON（`crates/db/src/settings_json.rs`）新增 `alert_notification` 區塊：
     - `enabled: bool`（預設 `false`）
     - `channel: "telegram" | "webhook"`（預設 `"telegram"`）
     - `telegram_bot_token: String`（**write-only**：後端落庫加密或脫敏保護，前端讀取接口只回傳 `telegram_bot_token_configured: bool`，絕不明文回顯！提交空串且未勾選清除時保留原值）
     - `telegram_chat_id: String`
     - `webhook_url: String`（僅允許 `https://` 公網地址，拒絕內網環回/鏈路本地元数据地址以防 SSRF！）
   - 測試接口：`POST /api/admin/access-operations/alert-test`（管理員權限，向當前已儲存或本次傳入的目標發送一條脫敏測試通知並回傳成功/失敗摘要）。
   - Worker 巡檢推播（`crates/worker/src/alerts.rs`）：
     - 在 Worker 主循環新增告警推播任務，每輪讀取當前真實派生的生產告警集合（節點心跳超時離線、SSL 證書失效/臨期/續期失敗、資料庫備份失敗）。
     - 以告警唯一鍵（`alert_kind + resource_id`）維護已通知狀態（可存於 `system_settings` 內部狀態鍵或輕量狀態表）：**僅在「新出現告警」與「先前已通知的告警恢復正常」時發送推播**，避免每分鐘重複轟炸。
     - 推播文案只允許包含節點/資源顯示名稱、告警類型、檢測時間與脫敏摘要，**嚴禁包含伺服器真實 SSH IP、Token、密碼或出口上游地址**。

---

### M4：前端「簡易模式 2.0」與總覽直達（對照設計圖 1）

1. **導航與總覽入口**：
   - `frontend/src/layouts/navigation.ts` & `AppShell.vue`：將 `簡易模式` 的圖示由重複的 `Connection` 改為獨立圖示（如 `SetUp` / `Operation` / `MagicStick`，在 `AppShell.vue` 註冊對應 `@element-plus/icons-vue` 圖示）。
   - `frontend/src/views/OverviewPage.vue`：在「日常工作」列表首位新增 **「簡易模式（快速配置）」** 入口卡片（跳轉 `/admin/quick-setup`，說明：「按步驟引導接入節點、建立線路、歸入分組與套餐授權」）。
2. **全鏈路進度條與斷鏈自動檢測（新建 `frontend/src/views/quick-setup/QuickPipelineBar.vue`）**：
   - 在 `QuickSetupPage.vue` 頂部展示 6 步即時狀態條：`① 接入節點（X 台在線）` → `② 設定入口（X 個啟用）` → `③ 統一出口（X 條可用）` → `④ 綁定線路（X 條已同步）` → `⑤ 加入分組` → `⑥ 套餐授權`。
   - **自動斷鏈提醒橫幅**：
     - 檢測 A：存在已啟用的綁定線路未加入任何已啟用分組 → 標黃提示「有 N 條已啟用線路尚未加入分組，用戶訂閱目前看不到」，點擊「一鍵補入分組」直接打開分組彈窗並自動預勾這 N 條未歸類線路。
     - 檢測 B：存在包含線路的已啟用分組未授權給任何套餐 → 標黃提示「有 N 個分組尚未授權給任何套餐」，點擊「一鍵授權套餐」直接打開套餐彈窗並預勾這些分組。
3. **解除分組與套餐彈窗「只能追加」及倍率鎖定（`QuickSetupPage.vue` + `operations.ts`）**：
   - 分組彈窗：既有成員**不再 `disabled` 灰掉**，管理員可直接勾選新增成員，也可取消勾選將原成員移出該分組（保留該分組原有 `country_code`、`sort_weight` 與已綁定 `rule_set_bindings` 不丟失）。
   - 套餐授權彈窗：已授權分組**不再 `disabled` 灰掉**，可自由勾選/取消勾選，且每一行已勾選分組右側提供 **`el-input-number` 倍率輸入框**（步進 `0.1`，最小 `0.1`，已有授權帶出原 `billingMultiplier`，新勾選預設 `1.0`），當場即可保存分組與倍率。

---

### M5：前端「出口管理」多條批量入庫 + 免手填 JSON + 排版文案修復（對照設計圖 2）

1. **修復頂部排版與過時文案（`frontend/src/views/LinePoolPage.vue`）**：
   - 將頂部 3 張統計卡的 `<el-col :xs="24" :sm="12" :md="6">` 改為 `:md="8"`（3 張卡對稱鋪滿 24 欄，消除右側 25% 空白）。
   - 將 `PageHeader` 的 `description` 更新為現行 V2 準確口徑：`"統一維護第三方供應商、普通自建與節點本機出口線路；入口管理綁定出口後歸入分組，再由套餐授權，真實出口憑證不暴露給用戶訂閱。"`
2. **抽出共用免 JSON 結構化協議欄位元件（新建 `frontend/src/views/shared/ExitProtocolFields.vue`）**：
   - 根據 `outboundType`（`vless` + `reality/tls/none`、`hysteria`、`trojan`、`shadowsocks`、`socks`、`http`）動態渲染結構化輸入欄位（UUID、Server Name/SNI、REALITY 公鑰、Short ID、Flow、加密方式、帳號、密碼等），並在欄位 `blur` 時做即時格式提示。
   - 雙向同步底層 `outboundConfig` / `streamConfig`，將原始 3 個 JSON 文本框收進預設摺疊的 `<details><summary>高級連接 / 傳輸 / 探測配置（自動生成 JSON，一般無需手填）</summary>...</details>`。
   - 在 `LinePoolPage`（拆出新增彈窗 `ExitCreateBatchDialog.vue`）、`ExitEndpointEditorDialog.vue`（非本機出口與本機出口均適用）與 `QuickExitDialog.vue` 統一複用，徹底消除體驗斷層。
3. **多條分享連結 / Clash YAML 批量預覽與一鍵入庫（新建 `frontend/src/views/line-pool/ExitCreateBatchDialog.vue`）**：
   - 當使用者貼上內容觸發 `parseThirdPartyLines` 且識別出 `>= 2` 條線路時（單條仍可直接預填下方結構化表單，也可一鍵切換批量模式）：
     - 顯示批量識別預覽表格：每行含勾選框（預設全選）、可就地微調的線路名稱、地區代碼、協議標籤、地址端口，以及頂部可選的「統一填入供應商名稱」。
     - 點擊「一鍵批量入庫（已選 N 條）」調用 `POST /api/admin/exit-endpoints/batch` 一次原子建立（在 `QuickExitDialog.vue` 中批量保存成功後，將全部返回的 `endpoint_ids` 帶回簡易模式下一步「綁定線路」草稿，實現「一次貼 10 條出口 → 下一步直接勾選這 10 條出口綁定香港入口」！）。

---

### M6：前端「線路 6 步可見性診斷」+「節點防封一鍵換域名 & 卡片修復」+「告警推播設置」（對照設計圖 3）

1. **線路詳情 6 步可見性診斷抽屜（新建 `frontend/src/views/lines/LineDetailDiagnosticDrawer.vue` & `lineDiagnostics.ts`）**：
   - 在 `LinesWorkspacePage.vue` 點開任意線路詳情時，頂部直接顯示「用戶訂閱可見性診斷清單」（全部基於現有真實控制面讀模型計算，絕不編造狀態）：
     1. **中轉節點在線**：節點未停用且心跳未離線。
     2. **Xray 配置已同步**：`configSynced && !configDirty && !configApplyError`（若失敗直接展示脫敏失敗原因）。
     3. **入口與綁定開關**：入口 `enabled` 且綁定 `enabled`。
     4. **出口啟用與探測狀態**：出口資源/端點均 `enabled`，且若開啟了阻斷不健康線路策略時組合探測未處於阻斷態。
     5. **已加入啟用中的訪問分組**：至少屬於 1 個 `enabled` 的 `lineGroup`（若未加入，提供快捷按鈕跳轉/打開分組歸類）。
     6. **所屬分組已授權給啟用套餐**：至少被 1 個啟用套餐包含（若未授權，提供快捷按鈕跳轉套餐授權）。
2. **中轉節點卡片優化與備用域名一鍵切流（`frontend/src/views/access-lines/RelayNodeCard.vue`）**：
   - **同 IP 備註去重**：當 `node.remark` 去空白後與 `node.publicHost`、` `${node.publicHost}:${node.publicPort}` ` 或 `node.ipDirectAddress` 相同時，不重複渲染第二行；若不同則顯示 `備註：...`。
   - **文案與無障礙修復**：修正 CF 域名錯誤的 `'HTTP-01 自動續約（免 token）'` 提示為準確的 `'CF 域名經 DNS-01 自動簽發/續期（未配 Token 時回退複用直連證書）'`；移除每行域名後面重複且無鍵盤焦點的 `<el-tag @click="renewSsl">`，統一保留卡片頂部標準 `<el-button>`「續期 SSL」。
   - **備用域名一鍵防封切流按鈕**：在每個域名的展示行顯示「當前承載 N 個入口」；當同節點存在同類型（或協議相容）的其他域名且當前有入口可切換時，在目標備用域名行提供 `<el-button>` **「將入口一鍵切到此域名」**（彈出確認框列明將從哪個舊域名遷移幾條入口，確認後調用 `POST /api/admin/access-nodes/:id/domains/switch` 並刷新列表）。
3. **監控中心主動告警推播設置（新建 `frontend/src/views/operations/OperationsAlertWebhookSection.vue`）**：
   - 掛入 `MonitorCenterPage.vue` 的「監控與保留設置」摺疊區內，提供啟用開關、通道選擇（Telegram / HTTPS Webhook）、Chat ID / Bot Token（密碼框，已配置時顯示「已配置，留空保持不變」）或 Webhook URL，以及「發送測試通知」按鈕。

---

### M7：前端「用戶中心」掃碼 + 一鍵導入 Clash + 排版配色修復與非同步載入（對照設計圖 4）

1. **手機掃碼與一鍵導入 Clash（`frontend/src/views/SubscriptionPage.vue` + 新建 `frontend/src/views/users/SubscriptionQrDialog.vue`）**：
   - 直接使用 `frontend/package.json` 已安裝的 `qrcode` 套件在瀏覽器本地生成 `subscription.subscriptionUrl` 的二維碼（嚴禁把訂閱連結發往任何外部第三方二維碼 API！）。
   - 在訂閱連結卡片提供三個清晰動作：
     - 主按鈕 **`⚡ 一鍵導入 Clash`**（觸發 `clash://install-config?url=${encodeURIComponent(subscription.subscriptionUrl)}&name=XrayC`）
     - 次按鈕 **`📱 手機掃碼導入`**（打開高清二維碼彈窗，桌面寬屏也可在卡片右側直接內嵌精簡二維碼預覽）
     - **`複製`** 與 **`重置訂閱連結`**。
2. **到期/高用量醒目提醒與 0 節點原因說明（`SubscriptionPage.vue`）**：
   - 套餐卡片標題右側展示「剩餘 X 天」標籤（`<= 3` 天為 `warning`，已過期為 `danger`，其餘 `success`）；流量進度條在 `>= 85%` 時轉為 `warning`、`100%` 時為 `exception`。
   - 當 `subscription.visibleLines.length === 0` 時，不再只渲染一張空表格，而是根據狀態顯示清晰的 `el-alert` / 引導說明（區分：① 套餐已過期、② 本週期流量已用盡、③ 當前套餐暫無已同步可用節點，並提供前往兌換碼/選擇套餐按鈕）。
3. **修復 3 卡對 4 欄空缺與統一設計色彩（`SubscriptionPage.vue`）**：
   - 將 `.usage-metric-grid` 的 `grid-template-columns: repeat(4, minmax(0, 1fr))` 修正為 `repeat(3, minmax(0, 1fr))`（窄屏 `@media (max-width: 900px)` 保持 `1fr`）。
   - 將 `.usage-metric` 硬寫的青綠色邊框與背景（`rgba(15, 118, 110, ...)`）統一改為全站主視覺紫藍色系變數（`var(--accent)` / `var(--el-color-primary-light-9)` / `var(--border)`）。
4. **重型彈窗非同步載入**：
   - 在 `QuickSetupPage.vue`、`AccessLinesPage.vue`、`UsersPage.vue`、`LinesWorkspacePage.vue`、`LinePoolPage.vue` 中，對初始隱藏的 Dialog / Drawer 改用 Vue `defineAsyncComponent` 按需載入。

---

## 四、測試、門禁與文檔同步要求

1. **自動化測試補齊**：
   - **Rust / PostgreSQL 集成測試**（新建 `crates/db/src/tests/part73.rs` 等，單檔 `<= 500` 行）：
     - 驗證 `list_plans` 與 `load_store_data_for_single_user` 的輸出與原全量裝載完全一致，且在多用戶 + 大量快照數據下正確隔離。
     - 驗證集合式批量 `sync_assignments_for_active_users` + Singleflight 與原逐用戶同步結果一致。
     - 驗證合併心跳寫入（Token 失敗拒絕、指標/TLS/內核狀態正確落庫）與 `rate_limit_buckets` 過期清理（保留 24h 內、刪除 24h 前）。
     - 驗證 `POST /api/admin/exit-endpoints/batch`（整批成功與單條違規整批回滾）、`POST /api/admin/access-nodes/:id/domains/switch`（合法切換置 `dirty` + 更新入口與線路地址、跨 `cf`/`direct` 協議不兼容時護欄攔截）、告警設定脫敏與 SSRF 攔截、Worker 告警去重與恢復通知、部署產物 `ReaderStream` 流式下載完整性。
     - 驗證 `access-agent` 的 P0 配置安全提交測試與自檢降頻退避邏輯。
   - **前端單測與瀏覽器 E2E**（Vitest + Playwright `smoke.spec.ts` / `runtime-no-mock.spec.ts`）：
     - 簡易模式斷鏈計算、可取消勾選分組/套餐與倍率提交。
     - 出口管理多條連結批量預覽與批量入庫、免 JSON 結構化欄位雙向同步。
     - 線路 6 步可見性診斷計算、節點備用域名一鍵切換互動、同 IP 備註去重。
     - 用戶中心本地 QR 生成、`clash://` 連結格式、0 節點原因提示及 3 欄網格渲染。
2. **必過門禁清單**：
   - `bash scripts/check-source-file-length.sh`（**必須 0 違規**）
   - `bash scripts/check-no-legacy.sh`（含 `check-docs-no-stale.sh`）
   - `bash scripts/verify-no-secrets.sh`
   - `cargo fmt --check`
   - `cargo clippy --workspace --all-targets -- -D warnings`
   - `XRAYC_FIELD_ENCRYPTION_KEYS=... cargo test --workspace`（含隔離 PostgreSQL 集成測試）
   - `cd frontend && npm test -- --run && npm run build`（或 `npm run test:unit && npm run build`）
   - 隔離環境下跑通真實後端瀏覽器 E2E（`smoke.spec.ts` 與 `runtime-no-mock.spec.ts`）與 `real-smoke.sh`。
3. **文檔同步**：
   - 同步更新 `开发方案.md`、`README.md`、`CHANGELOG.md`、`文档/架构/当前方案与运营闭环.md`、相關接口/前端/測試文檔，並在 `文档/每日记录/2026-12-30-日报.md` 記錄本次完整變更與實測證據。
