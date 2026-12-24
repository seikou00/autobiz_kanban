#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""**起一个测试要用的服务，并登记下来** —— 起了就得能停。

## 为什么不用 agent 自己 ``bash &`` 起

agent 自己起的后台进程，插件**不知道它的 PID**，也就没法负责停 ——
测试跑完、agent 被打断、服务都还留在机器上。这个脚本把启动收进插件：
PID 由插件拿到、落进 ``review/processes.json``，Stop hook 才停得掉。

## 为什么这个脚本必须跑在 py3

**Windows 上起的后台进程如果继承了调用方的 stdout 管道** ——
宿主（跑 hook / CLI 的那个进程）读输出时要等所有写端关闭，
而服务进程一直活着 → 宿主**一直等下去**（实测能把一次 1 秒的调用拖成 2 分钟）。

py3 的 subprocess 在 Windows 上用「不可继承句柄 + 显式传递」
（``close_fds=True``），起出来的服务**不持有调用方的管道**。
所以本脚本**要求 py3**（插件整体只支持 Python 3.7+），宿主命令用
``python`` 调它（它必须指向 Python 3）。

POSIX 上没有这个问题（``close_fds=True`` 即可），但同样统一走 py3。

## 用法

```bash
# 后端
python "<插件根目录>/hooks/start_service.py" --feature F1 \\
    --name backend --cwd "D:\\work\\backend" \\
    --wait-url "http://localhost:8080" -- mvn spring-boot:run -pl ruoyi-admin

# 前端
python "<插件根目录>/hooks/start_service.py" --feature F1 \\
    --name frontend --cwd "D:\\work\\frontend" \\
    --wait-url "http://localhost:5173" -- npm run dev
```

- 命令写在 ``--`` 之后（也可以用 ``--command "整串命令"``）；
- **配置覆盖用 ``--set``**（可重复给）—— **由插件翻译成对应启动方式的
  正确形态**，保证覆盖真的落到应用身上::

    --set server.port=18091 --set spring.profiles.active=dev

  直接写 ``mvn spring-boot:run -Dserver.port=18091`` **不生效** ——
  那个 ``-D`` 只是 Maven 自己的 user property，fork 出去的应用拿不到，
  应用照旧按 application.yml 启动（端口对不上 → 看着像「启动失败」）。
  插件会翻译成：
  - ``mvn spring-boot:run`` → ``-Dspring-boot.run.jvmArguments="-Dserver.port=18091"``
    （命令里本来就有 ``spring-boot.run.arguments`` 时合并进去，
    程序参数优先级更高）；
  - ``java -jar x.jar`` → ``java -Dserver.port=18091 -jar x.jar``；
  - ``java -cp ... Main`` → ``-D`` 插到主类之前；
  - ``npm run dev`` / ``node x.js`` → 环境变量 ``SERVER_PORT=18091``。
- **加密的配置值**：值以 ``BEE_ENC_COMMON_`` 开头（配置里加密过的那些）
  → 插件**自动解密**。``--set`` 的加密值以**环境变量**注入
  （``spring.datasource.password`` → ``SPRING_DATASOURCE_PASSWORD``），
  **明文不进命令行、不进登记表**；``--set-env NAME=<密文>`` 则按给定的
  变量名注入。**本机 JDK 缺国密算法时，应用自己解不开这些值**
  （``No such algorithm: SM4/ECB/NoPadding``）→ 用这条路把明文喂给它。
- **窗口**：Windows 上服务会开一个**用户看得见的 cmd 窗口**，日志同时打在
  窗口里和落进日志文件（tee）。起不到可见窗口就**明确报错**，不静默退到
  「用户什么都看不见」的隐藏档；确实要隐藏档就加 ``--allow-hidden``。
- **Windows Job 回收**：宿主 Job 禁止 breakaway 时会出现 ``[WinError 5] 拒绝访问``，
  独立窗口或 ``DETACHED_PROCESS`` 仍会被 Job 回收。插件会改用本机 WMI 在 Job
  外创建服务，登记为「WMI 独立窗口（脱离宿主job）」；WMI 不可用就明确失败，
  不套 ``while true; sleep`` 保活，也不假装服务还在运行。
- **classpath 超长（error 206）**：Windows 上 ``mvn spring-boot:run`` 会把几百个
  依赖 jar 的路径拼进 ``-cp``，超过命令行上限就报 206。插件**按项目 pom.xml 里
  的 Spring Boot 版本**决定怎么救：2.x 自动加 ``-Dspring-boot.run.fork=false``
  重试一次（该参数只在 2.x 有效）；**3.x 不重试**（3.0 起该属性已被移除，加了
  也被忽略），改为在失败消息里给出可抄的 ``java -jar`` 命令。
- **弹窗**：**起不来的时候**弹一个窗口，写明**根因**和**该改什么**
  （成功时安静 —— cmd 窗口已经在给实时日志了）。不想要就加 ``--no-popup``
  或设环境变量 ``AUTOBIZ_NO_POPUP=1``（无桌面环境 / CI 用）。
  弹窗只是感知层，它坏了不影响服务。
- ``--wait-url`` 会等这个地址能访问再返回（默认最多等 **600 秒** —— 前端 / 后端
  冷启动常常要好几分钟；实测「启动要 5 分钟」的服务在 299.8 秒才监听端口）；
- **等待期间盯着进程活不活**：进程自己退出会立刻报「启动失败」，不会留下
  一条「running」的假登记；等满超时但进程还在，会写明「进程还活着、
  地址访问不通」（多半是端口写错了）。
- **幂等**：同名服务还活着就**不重复起**，直接报「已经在跑」。
- **启动前端口预检**：``--wait-url`` 的端口**已经有人听**、而登记表里
  没有同名服务时**不启动** —— 那个服务不是用这个脚本起的，插件停不了它
  （Stop 只停登记过的）。探不了端口（地址认不出）就照常起。

## 产物

``<FEATURE_DIR>/review/processes.json`` —— 谁起的、什么命令、还在不在；
``<FEATURE_DIR>/review/logs/service-<name>.log`` —— 服务的输出。

只用标准库，**Python 3.7+**。
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


if __name__ == "__main__":
    from board_core.review import services  # noqa: E402

    def emit(stream, text):
        """写一行输出。"""
        try:
            stream.write(text)
            # **必须 flush** —— stdout 接管道时是块缓冲，不 flush
            # 进度行会卡在缓冲区里，要等进程结束才吐出来。
            # 等待就绪可能好几分钟，那段时间调用方（编排）看不到任何反馈。
            try:
                stream.flush()
            except Exception:
                pass
        except Exception:
            pass

    def parse_args(argv):
        parsed = {"feature": "", "project_dir": "", "name": "service",
                  "cwd": "", "cwd_provided": False, "wait_url": "", "wait_timeout": 600.0,
                  "ttl_minutes": None, "hard_ttl_minutes": None,
                  "command": "", "argv": [], "sets": [], "set_envs": [],
                  "allow_hidden": False, "no_popup": False}
        index = 0
        while index < len(argv):
            token = argv[index]
            if token == "--":
                parsed["argv"] = list(argv[index + 1:])
                break
            if token in ("--feature", "-f") and index + 1 < len(argv):
                parsed["feature"] = argv[index + 1].strip()
                index += 2
                continue
            if token in ("--project-dir", "--project") and index + 1 < len(argv):
                parsed["project_dir"] = argv[index + 1].strip()
                index += 2
                continue
            if token == "--name" and index + 1 < len(argv):
                parsed["name"] = argv[index + 1].strip()
                index += 2
                continue
            if token == "--cwd":
                parsed["cwd_provided"] = True
                if index + 1 < len(argv):
                    parsed["cwd"] = argv[index + 1].strip()
                    index += 2
                else:
                    parsed["cwd"] = ""
                    index += 1
                continue
            if token == "--wait-url" and index + 1 < len(argv):
                parsed["wait_url"] = argv[index + 1].strip()
                index += 2
                continue
            if token == "--wait-timeout" and index + 1 < len(argv):
                try:
                    parsed["wait_timeout"] = float(argv[index + 1])
                except ValueError:
                    pass
                index += 2
                continue
            # **闲置上限（分钟）** —— 服务「多久没人用」就被收掉。
            # 默认 60 分钟；测试特别久（冷启动 + 大套件 + 端到端）就调大。
            if token == "--ttl-minutes" and index + 1 < len(argv):
                try:
                    parsed["ttl_minutes"] = float(argv[index + 1])
                except ValueError:
                    pass
                index += 2
                continue
            # **绝对上限（分钟）** —— 测试阶段正在跑时的最终兜底。
            if token == "--hard-ttl-minutes" and index + 1 < len(argv):
                try:
                    parsed["hard_ttl_minutes"] = float(argv[index + 1])
                except ValueError:
                    pass
                index += 2
                continue
            if token == "--command" and index + 1 < len(argv):
                parsed["command"] = argv[index + 1].strip()
                index += 2
                continue
            # **配置覆盖** —— 可重复给：--set server.port=18091
            if token == "--set" and index + 1 < len(argv):
                parsed["sets"].append(argv[index + 1].strip())
                index += 2
                continue
            # **环境变量注入** —— 可重复给：--set-env MYSQL_PWD=<密文>
            # 值带 BEE_ENC_COMMON_ 前缀时**自动解密**（明文只进子进程环境，
            # 不进命令行、不进登记表）。
            if token == "--set-env" and index + 1 < len(argv):
                parsed["set_envs"].append(argv[index + 1].strip())
                index += 2
                continue
            # **允许隐藏档**（默认必须有用户看得见的 cmd 窗口）
            if token == "--allow-hidden":
                parsed["allow_hidden"] = True
                index += 1
                continue
            # **不要弹窗**（默认要弹 —— 用户要「感知到启动过程」）
            if token == "--no-popup":
                parsed["no_popup"] = True
                index += 1
                continue
            index += 1
        return parsed

    def _has_plugin_workspace(path):
        """这个目录下有没有 ``.autobizdevops``（插件工作目录的判据）。"""
        if not path:
            return False
        try:
            return os.path.isdir(os.path.join(path, ".autobizdevops"))
        except Exception:
            return False

    def _search_upwards(start):
        """从 ``start`` 往上找**含 ``.autobizdevops``** 的目录。

        手动跑脚本时没有 ``PROJECT_DIR`` / ``PLUGIN_WORKSPACE`` ——
        但**人通常就在项目目录里**（或至少在它下面）→ 自己找得到。
        """
        if not start:
            return None
        current = os.path.abspath(start)
        for _ in range(8):
            if _has_plugin_workspace(current):
                return current
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        return None

    def resolve_project_dir(args):
        """插件工作目录（**含 ``.autobizdevops`` 的那个目录**）。

        取值顺序：``--project-dir`` → env ``PROJECT_DIR`` → env
        ``PLUGIN_WORKSPACE`` → **从 ``--cwd`` 往上找** → **从当前目录往上找**。

        后面两步是**手动执行**的兜底 —— 人就在项目里，脚本却因为没有环境
        变量而报「认不出项目目录」。
        """
        raw = (args.get("project_dir")
               or os.environ.get("PROJECT_DIR")
               or os.environ.get("PLUGIN_WORKSPACE") or "")
        workspace = os.environ.get("PLUGIN_WORKSPACE")
        if raw:
            if os.path.isabs(raw):
                return os.path.normpath(raw)
            if workspace:
                return os.path.normpath(os.path.join(workspace, raw))
            # **相对路径 + 没有工作目录** → 往上找「谁下面正好有这个名字」
            current = os.path.abspath(os.getcwd())
            for _ in range(8):
                candidate = os.path.join(current, raw)
                if _has_plugin_workspace(candidate):
                    return os.path.normpath(candidate)
                parent = os.path.dirname(current)
                if parent == current:
                    break
                current = parent
            return None
        # **兜底：从 --cwd / 当前目录往上找**
        found = _search_upwards(args.get("cwd") or "")
        if found:
            return found
        return _search_upwards(os.getcwd())

    def resolve_feature(args):
        return (args.get("feature") or os.environ.get("FEATURE_ID") or "").strip()

    def _record_timeline(feature_dir, name, record):
        """把「起服务 + 等就绪」的耗时记进账本（失败也不影响流程）。"""
        try:
            from board_core.review import timeline
            waited = record.get("waitedSeconds") or 0.0
            state = record.get("waitState") or ""
            if state == "ready":
                status = timeline.STATUS_OK
            elif state == "timeout":
                status = timeline.STATUS_TIMEOUT
            elif state == "dead":
                status = timeline.STATUS_FAILED
            elif state == "unstable":
                # **起来了但不可用** —— 记成失败，不是成功。
                status = timeline.STATUS_FAILED
            else:
                status = timeline.STATUS_OK
            extra = {"logPath": record["log"]} if record.get("log") else None
            timeline.record(feature_dir, u"起服务 · %s" % name, phase="service",
                            status=status, duration_seconds=waited,
                            detail=u"等待 %s 就绪" % (record.get("waitUrl") or ""),
                            extra=extra)
            timeline.render_markdown(feature_dir)
        except Exception:
            pass


    def main(argv):
        args = parse_args(argv)
        feature = resolve_feature(args)
        if not feature:
            emit(sys.stderr, "[start_service] 没给 feature（--feature 或 FEATURE_ID）\n")
            return 1
        # **显式 cwd 是启动契约，不是提示** —— 不存在或不是目录就立即失败，
        # 绝不能把参数吞掉后让子进程继承宿主 cwd，在错误工程里启动。
        if args.get("cwd_provided"):
            cwd = args.get("cwd") or ""
            if not cwd or not os.path.isdir(cwd):
                emit(sys.stderr, u"[start_service] --cwd 不存在或不是目录：%s\n"
                     % (cwd or u"（空值）"))
                return 1
        else:
            cwd = None
        project_dir = resolve_project_dir(args)
        if not project_dir:
            emit(sys.stderr,
                 "[start_service] 认不出项目目录（PROJECT_DIR / PLUGIN_WORKSPACE）。\n"
                 "脚本要的不是仓库路径，而是**存放 .autobizdevops 的插件工作目录**。\n"
                 "可以直接抄这一条（把路径换成你的）：\n"
                 "  python \"%s\" --feature \"%s\" --project-dir \"D:\\kanban\\<项目名>\" "
                 "--name backend --cwd \"<代码目录>\" --wait-url \"<地址>\" -- <启动命令>\n"
                 % (os.path.abspath(__file__), args.get("feature") or "F-1"))
            return 1
        feature_dir = os.path.join(project_dir, ".autobizdevops", "features", feature)
        if not os.path.isdir(feature_dir):
            emit(sys.stderr, "[start_service] feature 目录不存在：%s\n" % feature_dir)
            return 1

        command = args.get("command")
        if not command and args.get("argv"):
            command = " ".join(args["argv"])
        if not command:
            emit(sys.stderr,
                 "[start_service] 没给要起的命令 —— 在 `--` 之后写，"
                 "或用 `--command \"整串命令\"`。\n")
            return 1

        # **先清扫上一次没停干净的** —— 登记失真（进程没了还写着 running）
        # 会让这次的幂等判断做出错误决定。
        services.sweep(feature_dir)

        # **启动前端口预检** —— 端口已经被别的东西占着（多半是用户自己在
        # 终端起的服务）就别起第二个：那个进程不在登记里，**插件停不了它**
        # （Stop 只停登记过的）。预检只是「提前说清楚」，探不了就照常起。
        blocked = services.precheck_port(
            feature_dir, args.get("name") or "service",
            args.get("wait_url") or "")
        if blocked:
            emit(sys.stdout, u"[start_service] 没启动：%s\n" % blocked)
            return 1

        # **等待期间的进度回报** —— 服务冷启动常常要好几分钟，
        # 中间一点反馈都没有，用户（和 agent）会以为卡死了。
        # 这里每 15 秒打一行「还在等 + 日志现在长什么样」。
        def _progress(elapsed):
            log_tail = services._log_tail(
                services._log_path(feature_dir, args.get("name") or "service"),
                max_lines=3, max_chars=300)
            emit(sys.stdout, u"[start_service] 还在等 %s（已过 %.0f 秒）%s\n" % (
                args.get("wait_url") or u"服务就绪", elapsed,
                (u"　日志末尾：%s" % log_tail.replace(u"\n", u" / "))
                if log_tail else u"　（日志暂时还没有输出）"))

        # **环境变量注入** —— --set-env NAME=<值>（值可以是 BEE_ENC_COMMON_ 密文，
        # 插件自动解密；**明文只进子进程环境**，不进命令行、不进登记表）。
        env_extra = {}
        env_notes = []
        for raw in (args.get("set_envs") or []):
            name, _, value = raw.partition("=")
            name = name.strip()
            if not name or not value.strip():
                emit(sys.stderr, "[start_service] --set-env 写成 `NAME=值` 的样子\n")
                return 1
            env_extra[name] = value.strip()
        if env_extra:
            from board_core.review import beecrypt
            for name, value in list(env_extra.items()):
                if beecrypt.is_encrypted(value):
                    try:
                        plain = beecrypt.decrypt_value(value)
                    except beecrypt.DecryptError as error:
                        emit(sys.stderr,
                             "[start_service] 环境变量 %s 的加密值解不开：%s\n"
                             % (name, error.describe()))
                        return 1
                    env_extra[name] = plain
                    env_notes.append(u"%s 已解密（%s）"
                                     % (name, beecrypt.mask(plain)))

        # **自定义容器的端口覆盖未知** —— 在 spawn 前拦下未确认的端口覆盖，
        # 不让调用方先按错误端口起服务再等几分钟超时。
        if (args.get("sets")
                and services.launch_overrides.port_of_pairs(args.get("sets"))):
            from board_core.review import repoexplore
            capability = repoexplore.detect_port_capability(
                command, args.get("cwd") or "")
            warning = repoexplore.port_override_warning(capability)
            if warning:
                emit(sys.stdout, u"[start_service] 没启动：%s\n" % warning)
                return 1

        record, message = services.start(
            feature_dir, args.get("name") or "service", command,
            cwd=cwd,
            wait_url=args.get("wait_url") or None,
            wait_timeout=args.get("wait_timeout"),
            ttl_minutes=(args.get("ttl_minutes")
                         if args.get("ttl_minutes") is not None
                         else services.DEFAULT_TTL_MINUTES),
            hard_ttl_minutes=(args.get("hard_ttl_minutes")
                              if args.get("hard_ttl_minutes") is not None
                              else services.DEFAULT_HARD_TTL_MINUTES),
            overrides=args.get("sets") or None,
            env_extra=env_extra or None,
            require_console=not args.get("allow_hidden"),
            # **环境变量也能关弹窗** —— 无桌面环境（CI / 服务器 / 单测）
            # 没有 GUI 可弹，或者干脆不想被打扰。
            show_popup=not (args.get("no_popup")
                            or os.environ.get("AUTOBIZ_NO_POPUP")),
            on_progress=_progress)
        wait_state = record.get("waitState")
        if wait_state == "timeout":
            # **对外只有一个主结论：未就绪**。进程活着不是启动成功；
            # 但也不自动杀它，保留现场与看门狗，并给明确的强制停止命令。
            emit(sys.stdout, u"**启动结论：未就绪（timeout）** —— %s\n"
                 % (record.get("readyNote") or message))
            if record.get("watchdogPid"):
                watchdog_text = u"看门狗已保留（pid %s）" % record["watchdogPid"]
            else:
                watchdog_text = (u"看门狗未启动（%s）"
                                 % (record.get("watchdogNote") or u"原因未知"))
            emit(sys.stdout, u"进程仍保留，%s；本脚本不会自动停止超时进程。\n"
                 % watchdog_text)
            stop_script = os.path.join(ROOT, "hooks", "stop_services.py")
            stop_command = (u'"%s" "%s" --feature "%s" --project-dir "%s" '
                            u'--name "%s" --force'
                            % (sys.executable, stop_script, feature, project_dir,
                               args.get("name") or "service"))
            emit(sys.stdout, u"确认不需要该进程后停止：%s\n" % stop_command)
        else:
            emit(sys.stdout, message + "\n")
        # **耗时账本** —— 起服务等就绪花了多久，记下来（冷启动动辄好几分钟）。
        _record_timeline(feature_dir, args.get("name") or "service", record)
        # **回显实际用的命令与覆盖** —— 「改了没生效」时第一眼要看的就是这两行。
        if record.get("command"):
            emit(sys.stdout, u"实际启动命令：%s\n" % record["command"])
        if record.get("overrides"):
            emit(sys.stdout, u"本次覆盖：%s\n" % u"、".join(record["overrides"]))
        if env_notes:
            emit(sys.stdout, u"注入的环境变量：%s\n" % u"、".join(env_notes))
        # **弹窗状态** —— 成功路径不弹（cmd 窗口给实时日志），
        # **起不来才弹**，写明根因与该改什么。
        if record.get("popupVisible"):
            emit(sys.stdout, u"弹窗：已弹出「%s 启动失败」提示窗"
                             u"（写明了根因与该改什么）\n"
                             % (args.get("name") or "service"))
        elif args.get("no_popup"):
            emit(sys.stdout, u"弹窗：已关（--no-popup）\n")
        emit(sys.stdout, u"窗口：%s\n" % (
            u"可见 cmd 窗口（用户能在窗口里看日志）"
            if record.get("consoleVisible")
            else u"⚠ 没有可见 cmd 窗口，日志只在文件里"))
        emit(sys.stdout, "登记在 %s\n" % services.registry_path(feature_dir))
        if wait_state and wait_state != "timeout":
            labels = {"ready": "就绪",
                      "dead": "进程中途自己退出了",
                      "unstable": "起来了但不应答（半死或已退出）"}
            emit(sys.stdout, "等待结果：%s\n" % labels.get(wait_state, wait_state))
        # **「起来了」不等于「可用」** —— 端口在监听但请求全部超时，
        # 这种服务上跑测试只会得到一堆超时。返回非 0，让 agent 知道
        # **先重启服务再继续**，别把超时当成测试失败。
        if record.get("status") == "unhealthy":
            emit(sys.stdout, u"**服务不可用** —— %s\n"
                 % (record.get("readyNote") or u"探活发现不应答"))
            return 1
        # **进程起来了又自己死了 = 没起来** —— 返回非 0，让 agent 知道
        # 不能继续拿它当「服务已就绪」用。
        if record.get("status") == "failed":
            return 1
        # **超时不是成功** —— 进程与看门狗保留，但调用方必须看到非零退出码。
        if wait_state == "timeout":
            return 1
        if record.get("pid"):
            return 0
        return 1

    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception as error:
        # **未预期异常必须让调用方看见失败** —— 不能把运行时错误报成成功。
        import traceback
        emit(sys.stderr, "[start_service] 出错：%s\n" % error)
        emit(sys.stderr, traceback.format_exc())
        sys.exit(1)
