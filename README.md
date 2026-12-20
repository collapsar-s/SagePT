# SagePT

> **当前版本：0.2.0** · **本地优先的智能安全作业平台。**
> 面向已获书面授权的渗透测试、安全研究与教学实验，围绕「项目 → 探测 → 资产 → 漏洞 → 报告」组织安全工作，并用 AI、工作流与知识库辅助分析与执行。

SagePT 不是把扫描器简单堆进一个界面。它把安全作业拆成可追踪的项目、任务、资产和漏洞，把执行能力统一收口到 Go 核心，把 AI 限定为「理解意图、选择能力、创建任务」，而不是绕过治理直接扫描。

> 本项目仅适用于**已获授权**的目标。使用者应自行确认测试范围、授权文件与当地法律法规。

---

## 0.2.0 更新摘要

- **AI 对话优化**：完成 AI 能力中心建设、执行可靠性增强与 Markdown 对话模板升级。
- **工作流优化**：完成工作流持久步骤、可控续跑与节点配置体验升级。
- **任务中心**：完成任务执行治理、授权基线与执行计划版本化升级，优化任务中心界面。
- **项目管理**：完成项目级隔离与知识域治理，桌面端改为窗口级工作区，业务入口必须显式打开项目。
- **UI 设计**：重构项目上下文分层与项目中心交互。

完整说明见 [SagePT 0.2.0 更新说明](docs/update_note/v0.2.0.md)。

---

## 项目定位

SagePT 由三条主线组成：

1. **安全作业线**：项目 → 信息探测 → 资产沉淀 → 漏洞发现 → 证据确认 → 报告 → 知识沉淀。
2. **能力执行线**：Tool → Skill → Workflow / Agent → Task → Go Engine → 结果解析。
3. **AI 智能线**：AI 助手 / 智能体 → 意图理解 → RAG 检索或创建任务 → 结果回填。

它更关注「谁在什么项目里、对什么目标、用什么工具、执行了什么、留下了什么证据」，而不是只追求扫描命令能不能跑。

---

## 核心能力

### 平台入口

- **项目中心**：新建、编辑、归档、恢复项目，并显式打开项目进入当前窗口的专属工作空间。
- **工具与集成**：内置工具、外部工具、模型通道、API Key、第三方数据源与 MCP 服务。
- **系统设置**：主题、界面密度、通知、存储用量、日志与审计记录。

### 项目工作空间

- **仪表盘**：项目、任务、资产、漏洞统计，最近活动与系统健康状态。
- **AI 助手**：带工具调用能力的流式对话，可检索知识库、查询业务数据、创建任务。
- **工作流**：可视化编排条件、循环、工具、技能、HTTP/API 与数据转换节点。
- **任务中心**：统一查看任务进度、执行日志、产出与错误；支持取消、暂停、恢复、重试和重新执行。

### 安全业务

- **信息探测**：端口扫描、子域名收集、DNS 解析、HTTP 探测、IP 存活、指纹识别、目录发现等。
- **资产中心**：资产台账、资产关系、变化记录与资产详情。
- **漏洞中心**：漏洞登记、生命周期流转、证据门槛、POC 关联与报告入口。

### AI 与知识

- **知识库**：文档入库、切片、全文检索、向量检索与混合检索。
- **Payload 速查**：按分类检索 Payload 与工具命令，支持变量替换和 WAF 变体查看；只读、不执行。
- **技能中心**：把已登记工具封装为可复用的标准能力。
- **智能体**：目标驱动运行、技能绑定、运行轨迹、中止与继续运行。

### 项目隔离与知识域

- 每个窗口打开一个项目后获得独立项目作用域；未打开项目时只提供平台级入口。
- 资产、漏洞、任务、工作流、智能体、知识、AI 会话、文件与事件均受项目边界约束。
- 系统知识、平台知识、项目知识三类知识域分别固定来源与版本，避免跨项目混用。
- 关键写操作继续写入独立 HMAC 审计链，项目内记录按当前作用域追溯。

---

## 系统架构

```mermaid
flowchart LR
    UI["PyQt6 桌面客户端<br/>app/"]
    CORE["Go 核心服务<br/>core/"]
    AI["Python AI 层<br/>ai/"]
    DB[("业务库<br/>SQLite")]
    AUDIT[("审计库<br/>SQLite + HMAC 链")]
    VEC[("向量库<br/>ChromaDB")]
    TOOLS["内置工具 / 外部工具"]
    MCP["MCP / HTTP API"]

    UI <-- "gRPC · 仅 127.0.0.1" --> CORE
    CORE <-- "stdio JSON-RPC" --> AI
    CORE --> DB
    CORE --> AUDIT
    AI --> VEC
    CORE --> TOOLS
    CORE --> MCP
```

### 三端职责

| 层 | 职责 | 不做什么 |
|---|---|---|
| **PyQt6 客户端 `app/`** | 展示、交互、状态、客户端偏好、调用服务层 | 不直接访问 SQLite，不实现扫描与安全校验 |
| **Go 核心 `core/`** | 任务引擎、工具登记、执行器、出站控制、审计链、业务存储、MCP 服务 | 不做模型推理与 Agent 编排 |
| **Python AI 层 `ai/`** | 模型调用、RAG、Agent 循环、Workflow 草稿生成、向量索引 | 不直接写业务库，不直接执行安全工具 |

### 通信与数据

- GUI ↔ Core：本机 gRPC，绑定 `127.0.0.1`，带握手令牌。
- Core ↔ Python：子进程 stdin/stdout 上的 stdio JSON-RPC 2.0。
- 对外 MCP：本机 Streamable HTTP，默认关闭，独立令牌，仅监听回环地址。
- 业务库、审计库与向量库分开放置；业务数据由 Go 核心单写。

---

## 安全模型

SagePT 的关键约束不是界面提示，而是落在代码路径上的：

- **单一任务入口**：界面、AI、工作流创建的扫描任务都进入同一个任务创建路径。
- **工具登记后执行**：未登记工具无法创建任务；工具校验失败按拒绝处理（fail-closed）。
- **出站单点收口**：执行器只拨任务声明的目标与端口，不提供任意 URL 的隐式出站。
- **AI 不直接执行工具**：AI 只能通过核心创建任务，执行仍由任务引擎和工具注册表控制。
- **审计先写后做**：关键写操作走审计三段式，审计库与业务库分离。
- **本机优先**：核心、MCP 与控制面默认只监听 `127.0.0.1`，不是公网服务。
- **敏感状态不入库**：`data/`、模型密钥、IPC/MCP 令牌和运行时日志不进入版本库。

---

## 技术栈

| 领域 | 技术 |
|---|---|
| 桌面界面 | Python 3.12、PyQt6、QtSvg、QPainter |
| 核心服务 | Go 1.26+、gRPC、SQLite、MCP |
| AI 层 | Python、httpx、ChromaDB、ONNX Runtime、Hugging Face Hub |
| 契约 | Protocol Buffers / gRPC、stdio JSON-RPC 2.0 |
| 数据 | SQLite 业务库 + 独立审计库 + ChromaDB 向量库 |
| 报告 | Markdown / HTML / PDF，PDF 带完整性签名 |

---

## 快速开始

### 环境要求

- macOS 12+ 或 Windows 10/11
- Python 3.12（当前开发环境）
- Go 1.26+

### 安装依赖

```bash
git clone https://github.com/collapsar-s/SagePT.git
cd SagePT

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Windows PowerShell 使用：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 构建 Go 核心

```bash
cd core
mkdir -p ../.cache/bin
go build -o ../.cache/bin/sagept-core ./cmd/sagept-core
cd ..
```

### 启动桌面客户端

```bash
.venv/bin/python main.py
```

客户端启动时会连接本机核心；找不到核心进程时会尝试拉起 `.cache/bin/sagept-core`。核心启动后会自动拉起 Python AI 子进程。

### 首次配置

- 在「工具与集成 → 模型配置」中配置模型服务通道与 API Key。
- 外部工具（如 nmap、subfinder、httpx、nuclei）需要自行安装并登记，平台不会自动下载。
- 知识库语义检索需要本机模型；首次使用可在知识库设置中手动下载或放置模型。
- 运行时数据默认写入 `data/`，该目录不进入 Git。

---

## 目录结构

```text
SagePT/
├── app/                  PyQt6 桌面客户端
│   ├── ui/               页面、组件、主题、导航
│   ├── services/         界面服务层
│   ├── infrastructure/   gRPC、数据源、启动与配置
│   ├── domain/           领域模型（预留层）
│   └── application/      应用层（预留层）
├── core/                 Go 核心服务
│   ├── cmd/              核心与 CLI 入口
│   ├── internal/         任务、执行、存储、审计、MCP、工作流
│   └── gen/              Go protobuf 生成代码
├── ai/                   Python AI 层
│   ├── llm/              模型供应商适配
│   ├── assistant/        对话编排
│   ├── agents/           Agent 运行循环
│   ├── rag/              混合检索
│   ├── embedding/        向量化与索引
│   └── protocols/        stdio JSON-RPC
├── proto/                跨端契约
├── migrations/sqlite/    SQLite 迁移
├── docs/                 使用说明书与架构图
├── scripts/dev/          开发、验收与诊断脚本
├── tests/unit/           Python 单元测试
├── configs/              可提交的默认配置
├── data/                 运行时数据（不入库）
└── tools/                外部工具扩展目录（预留）
```

---

## 开发与验证

```bash
# Python 模块导入检查
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/check_imports.py

# Python 单元测试
.venv/bin/python -m unittest discover -s tests/unit -q

# Go 全量测试
cd core && go test -count=1 ./...

# 界面结构检查
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/dev/audit_ui.py
```

使用说明与项目概览见：

- [SagePT 0.2.0 更新说明](docs/update_note/v0.2.0.md)
- [使用说明书 V1.0](docs/SagePT_使用说明书_V1.0.md)
- [架构流程图](docs/architecture/流程图.png)

---

## 数据与隐私

公开仓库只包含源码、使用文档、架构图与运行必需的样例数据，不包含：

- 内部设计方案、开发任务、审计记录、交接材料与历史截图；
- `data/` 中的业务库、审计库、向量库、日志、备份与运行时令牌；
- `.config/` 中的本机模型配置与偏好；
- `.workbuddy-ai/`、`.workbuddy/` 中的助手工作记忆；
- 外部参考资料、论文构建产物与运行截图。

完整内部历史与资料由所有者单独保存，不随公开仓库发布。

---

## 第三方素材与许可

| 素材 | 来源 | 许可 | 用法 |
|---|---|---|---|
| **Payloader** Payload 速查数据 | [3516634930/Payloader](https://github.com/3516634930/Payloader) | AGPL-3.0 | 转换后作为 Payload 速查样例与可选导入数据，界面保留来源与许可声明 |
| **Noto Sans SC** | [Google Fonts / Noto](https://fonts.google.com/noto/specimen/Noto+Sans+SC) | SIL Open Font License 1.1 | 用于 PDF 中文字形嵌入，许可全文随字体文件保存 |

再分发本项目或其中第三方内容时，请保留对应许可与出处声明。
