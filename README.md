# 共享库补丁后待重启进程巡检服务（libcheck-inspector）

共享库（`.so`）打完补丁后，值班员需要知道**哪些正在运行的 Linux 进程仍然装载着旧库**。
本服务通过 FastAPI 接收库的绝对路径和一组 PID，读取**真实 `/proc/<pid>/maps`**，
按**设备号 + inode** 区分同一路径上的新旧映射，核对标为 `(deleted)` 的映射，
并对扫描期间退出 / PID 被复用的进程标记「待复查」。整份报告始终针对**同一个磁盘版本**
比对并注明该版本；若扫描期间磁盘版本发生变化，自动重扫，预算耗尽则把报告标为 **stale（过期）**。

## 判定逻辑

| 现象 | 依据 | 报告结果 |
|---|---|---|
| 映射的 dev+inode 与当前磁盘文件一致 | `/proc/pid/maps` vs `stat(2)` | `current`，无需重启 |
| 映射行带 `(deleted)`（旧文件已被 unlink） | maps 路径后缀 | `deleted` → `needs_restart` |
| 同路径但 inode/设备号不匹配（就地换库后的旧 inode） | dev+inode 数值比较 | `stale_inode` → `needs_restart` |
| 一个进程同时持有旧（deleted）+ 新映射 | 多 inode 分组 | 只要存在非 current 分组即 `needs_restart` |
| 扫描中进程消失 | maps 读取前后两次 PID/starttime 校验 | `recheck`（注明退出） |
| 扫描中 PID 被复用 | `/proc/pid/stat` 第 22 字段 starttime 变化 | `recheck`（注明 PID reuse） |
| 无权限读取 /proc | EACCES | `recheck`（注明权限原因） |
| 扫描期间磁盘版本变化 | 扫描前后各 `stat` 一次，比较 dev/inode/size/mtime（可选 sha256） | 自动整轮重扫；超过 `max_retries` 后 `stale=true` |

设备号说明：内核 maps 中设备号是十六进制 `major:minor`（tmpfs 主设备号补零显示为
`00:41`），因此代码按数值比较而非字符串比较。

## 目录结构

```
app/
  procfs.py    # /proc 读取层（PROC_ROOT 可注入，便于单测）
  library.py   # 磁盘版本身份：(dev, inode, size, mtime_ns, 可选 sha256)
  scanner.py   # 扫描编排、分组判定、重扫/过期判定
  models.py    # Pydantic 请求/报告模型
  demo.py      # /docs 演示用 worker 与换库管理
  main.py      # FastAPI 路由
demo/
  libdemo.c    # 演示用共享库（编译 v1/v2 两个版本）
  worker.py    # dlopen 库并常驻的演示进程
  build_demo.sh
tests/         # 伪造 /proc 单测 + 真实进程集成测试（19 个）
Dockerfile
docker-compose.yml
```

## 用 Docker Compose 启动

```bash
docker compose up --build
# 打开 http://localhost:8000/docs
```

`docker-compose.yml` 使用 `pid: host`，使容器内服务可以读取**宿主机真实 /proc**，
从而巡检宿主机进程；并附加 `SYS_PTRACE` / `DAC_READ_SEARCH` 以读取其他用户进程的
maps（同用户进程则不需要）。

不使用 `pid: host` 的替代方式（只能看到本容器命名空间内的进程）：

```bash
docker run --rm -v /proc:/host/proc:ro -e PROC_ROOT=/host/proc \
  -p 8000:8000 libcheck-inspector:latest
```

## 在 /docs 上的演示流程（实际装载 → 同路径换库 → 巡检）

1. `POST /demo/workers`：启动一个 dlopen 演示库（v1）的常驻 worker，返回其 PID
2. `POST /scan`，body：`{"library_path": "/tmp/libcheck-demo/libdemo.so", "pids": [<PID>]}`
   → 进程状态 `current`，报告注明基线磁盘版本（dev/inode/size/mtime）
3. `POST /demo/replace-library`：以 `rename(2)` **原子换库**，路径不变、inode 变化
4. 再次 `POST /scan` → 旧映射变成 `(deleted)` 的旧 inode，进程 `needs_restart`
5. `POST /demo/workers/{pid}/stop` 后重新 `POST /demo/workers` → 新进程映射新 inode，恢复 `current`

其他场景：
- 扫描中换库：扫描实现会在发现磁盘版本变化后整轮重扫（可用环境变量
  `SCAN_RACE_DELAY_MS` 在扫描窗口注入延迟做确定性复现）
- 进程退出 / PID 不存在：对应 PID 标 `recheck`
- 强身份校验：请求加 `"hash_content": true`，磁盘版本附带 sha256

## API 摘要

`POST /scan`

```json
{
  "library_path": "/opt/app/lib/libdemo.so",
  "pids": [1234, 1235],
  "hash_content": false,
  "max_retries": 2
}
```

返回报告（节选）：

```json
{
  "stale": false,
  "scan_attempts": 1,
  "rescan_reasons": [],
  "baseline_disk_version": {"dev": 65, "inode": 12617508, "size": 15136, "mtime_ns": "...", "sha256": null},
  "library": {
    "pids_needing_restart": [1234],
    "pids_to_recheck": [],
    "pids_current": [1235],
    "pids_not_loaded": []
  }
}
```

## 本地开发与测试

```bash
python3 -m venv --without-pip .venv   # 若系统没有 ensurepip
# 向 venv 引导 pip 后：
.venv/bin/pip install -r requirements.txt
demo/build_demo.sh
.venv/bin/pytest -q                    # 19 个测试（含真实进程集成测试）
DEMO_DIR=/tmp/libcheck-demo .venv/bin/uvicorn app.main:app --port 8000
```

## 设计约束与边界

- 按**绝对路径**匹配（同时比较 `realpath`，兼容通过软链装载的情况）；不按 soname 模糊匹配
- 报告内所有结论只针对 `baseline_disk_version` 这一个磁盘版本，杜绝跨版本混比
- 磁盘文件已删除时仍可报告：`disk_present=false`，旧映射按 deleted/stale 判定
- 读取 /proc 需要相应权限（root 或同用户），无权限时标 `recheck` 而非猜测
