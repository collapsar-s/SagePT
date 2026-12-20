"""SagePT 界面层 —— 唯一允许 import PyQt6 的地方。

本包内的所有内容都只负责「把状态画出来、把操作收进来」，不承担任何核心安全逻辑：
    - 不发起扫描 / 探测 / 请求
    - 不直连数据库
    - 不自行实现执行校验（校验只有 Go Core 一份实现）

分工：
    shell/        主窗口与应用框架（侧栏 / 顶栏 / 路由 / 状态栏）
    navigation/   导航结构定义（唯一信息架构真相源）
    pages/        业务页面（每页一个包）
    widgets/      通用基础控件（按钮 / 徽标 / 输入 / 开关 / 分页）
    components/   界面组合组件（卡片 / 表格 / 图表 / 流程条 / 三栏布局）
    theme/        主题（设计令牌 + QSS + 图标）—— 唯一视觉真相源
    panels/       可独立挂载的子面板
    dialogs/      弹窗
    models/       UI 数据模型
    delegates/    Qt 委托
    resources/    UI 资源

当前状态：11 个子目录**全部已建立**。其中 `panels/ dialogs/ models/ delegates/
          resources/` 仍是空架子（只有 `__init__.py`），等有对应内容时再放 ——
          放哪见设计方案 §3.7.5 的决策规则，不要"先建着以后再说"。
"""
