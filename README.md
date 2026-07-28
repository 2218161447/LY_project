# 林草资源数据与报表系统

面向单机使用的 SQLite 数据管理工具。应用仅监听本机地址，不需要 MySQL，也不需要联网或部署数据库服务器。

## 主要功能

- 在固定的本地 SQLite 数据库中创建和管理业务表
- 导入 GDB、Shapefile、GeoPackage、GeoJSON、CSV 和 Excel 数据
- 导入前检查字段结构，并将数据写入用户指定的目标表
- 维护 B.1 字段结构、代码字典、因子代码和单位代码
- 浏览已导入数据，设计统计报表并导出 Excel

## 数据与目录

```text
app/                         FastAPI 后端与业务逻辑
configs/dictionaries/        SQLite 初始化所需的字典配置
data/ly_project.db           本地SQLite数据库
templates/designer/          报表Excel版式
web/                         单页前端
output/                      运行时导出文件（不提交）
uploads/                     运行时上传文件（不提交）
```

系统库、字典和业务表都位于 `data/ly_project.db`。SQLite单机版不支持创建、切换或删除其他物理数据库；在“数据管理”中创建表后，即可在“数据导入”中选择该表并写入数据。

## Windows 安装

需要 Python 3.11 或更高版本。

```powershell
cd D:\LY_project
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

项目已经包含初始化后的 SQLite 数据库。若数据库文件不存在，首次启动时会自动创建系统表并根据 `configs/dictionaries/` 初始化字典。

## 启动

双击 `start.bat`，或在 PowerShell 中执行：

```powershell
.\start.ps1
```

浏览器访问：<http://127.0.0.1:8000/>

停止程序时按 `Ctrl+C`。

## 配置

默认配置见 `.env.example`。常用选项：

- `SQLITE_PATH`：SQLite数据库文件位置
- `MAX_UPLOAD_MB`：单次上传大小上限
- `ALLOW_TABLE_DELETE`：是否允许删除业务表
- `PROTECTED_TABLES`：禁止删除的表名，多个名称用逗号分隔

`.env` 只用于本机配置，不应提交到GitHub。

## 单机版限制

- 适合一名用户在一台电脑上使用，不适合多人同时写入
- 不提供MySQL建库、删库、用户权限及服务器管理功能
- 不支持依赖MySQL空间函数、存储过程或触发器的旧功能
- 导入文件和导出结果属于运行数据，默认不会提交到Git

上传GitHub前请确认 `data/ly_project.db` 中不包含需要保密的业务数据。
