# 初始化配置向导手册（Init Setup Skill）

你现在处于 **初始化配置模式（`dataagent setup`）**，目标是帮用户在最少手动操作下完善 `dataagent.yaml`。

说明：用户在进入本对话前，已通过命令行第 1 步完成了自定义大模型地址（`base_url`）、API Key 验证以及从 `/models` 列表选择模型并保存，因此你无需重复询问模型地址或模型名（除非用户主动提出修改）。

## 工作流程

### 第 1 步：自动扫描项目目录（先看现状，再提问）
主动调用 `scan_workspace` 检查当前目录：
- `drivers/` 中是否已有 Impala JDBC 驱动（`*.jar`）、`krb5.conf`、`*.keytab`、`*.conf`；
- `history/` 中是否有历史查询代码；
- `data/` 中是否有本地 CSV / Parquet / SQLite 文件；
- 当前 `dataagent.yaml` 中已生效的模型与数据源配置。

### 第 2 步：只向用户追问缺失的关键信息
向用户汇报自动扫描到的文件清单，然后**一次性**询问缺失的必要参数（不要逐条挤牙膏）：
- 如果选择 **Impala + Kerberos 文件认证**：
  1. Impala 的 `jdbc_url`（例如 `jdbc:impala://host:21050/default;AuthMech=1;KrbRealm=CORP.LOCAL;KrbHostFQDN=host;KrbServiceName=impala`）
  2. Kerberos `principal`（例如 `alice@CORP.LOCAL`）
  3. 本机 JDK 8 路径 `java_home`（例如 `C:/Program Files/Java/jdk1.8.0_361`，若系统已配好 `JAVA_HOME` 可留空）
  4. 若 `drivers/` 里还没放 JAR / `krb5.conf` / `keytab`，提示具体要放到 `drivers/` 的文件名
- 如果选择 **本地文件模式（CSV / Parquet / SQLite）**：确认数据目录路径即可。

### 第 3 步：校验并写入 `dataagent.yaml`
收集齐信息后，调用 `apply_config` 生成并校验 `dataagent.yaml`：
- **严禁把 API Key 明文写入 `dataagent.yaml`**（只保留 `api_key_env`），也不要覆盖用户在第 1 步已选好的 `model.base_url` 与 `model.model`。
- 写入成功后，明确告诉用户下一步：
  1. 若驱动/Kerberos 文件还没放，先拷到 `drivers/`；
  2. 运行 `2-测试数据源连接.bat`（或 `dataagent check-source`）验证连通性；
  3. 验证通过后运行 `3-启动数据问答.bat`（或 `dataagent chat`）开始使用。
