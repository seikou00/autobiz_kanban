# -*- coding: utf-8 -*-
"""纯函数自检：profile 识别 + fork=false 覆盖改道 + jvmArguments 救回。"""
import sys
sys.path.insert(0, '.')
from board_core.review import launch_overrides, runtimeconfig, services

fails = []


def check(label, ok, detail=""):
    print(u"[%s] %s%s" % (u"通过" if ok else u"**失败**", label,
                           (u" —— " + detail) if (detail and not ok) else u""))
    if not ok:
        fails.append(label)


# ── profile 识别 ────────────────────────────────────────────────────
cmd = (u'mvn -B spring-boot:run -Dspring-boot.run.fork=false '
       u'-Dspring-boot.run.arguments="--server.port=18093 '
       u'--spring.profiles.active=dev"')
check(u"应用参数里的 profile 被认出",
      runtimeconfig.profile_from_command(cmd) == [u"dev"],
      repr(runtimeconfig.profile_from_command(cmd)))

check(u"系统属性里的 profile 被认出",
      runtimeconfig.profile_from_command(
          u"mvn spring-boot:run -Dspring.profiles.active=local") == [u"local"])

check(u"插件自己的 profile 通道被认出",
      runtimeconfig.profile_from_command(
          u"mvn spring-boot:run -Dspring-boot.run.profiles=dev,local")
      == [u"dev", u"local"],
      repr(runtimeconfig.profile_from_command(
          u"mvn spring-boot:run -Dspring-boot.run.profiles=dev,local")))

check(u"环境变量里的 profile 被认出",
      runtimeconfig.profile_from_env(
          {"SPRING_PROFILES_ACTIVE": "prod"}) == [u"prod"])

check(u"启动覆盖里的 profile 优先级最高",
      runtimeconfig.resolve_profile(
          None, command=cmd,
          overrides=[("spring.profiles.active", "override")])[0]
      == [u"override"])

# ── fork=false 时覆盖改道 + jvmArguments 救回 ───────────────────────
command = (u'mvn -B spring-boot:run -Dspring-boot.run.fork=false '
           u'-Dspring-boot.run.jvmArguments="-Dspring.profiles.active=dev '
           u'-Xmx512m"')
new_command, notes = launch_overrides.apply(command, [("server.port", "18093")])
print(u"新命令：%s" % new_command)
for note in notes:
    print(u"  · %s" % note)
check(u"fork=false 下覆盖走 spring-boot.run.arguments",
      u"spring-boot.run.arguments" in new_command
      and u"--server.port=18093" in new_command)
check(u"jvmArguments 里的 profile 被救回成应用参数",
      u"--spring.profiles.active=dev" in new_command)
check(u"转不了的 JVM 参数被如实报出来",
      any(u"-Xmx512m" in note for note in notes))
check(u"端口没有被塞进 jvmArguments",
      u'jvmArguments="-Dspring.profiles.active=dev -Xmx512m"'
      in new_command)

# ── 206 重试：2.x 重试且覆盖同步，3.x 不重试 ─────────────────────────
base = (u'mvn -B spring-boot:run -Dspring-boot.run.jvmArguments='
        u'"-Dserver.port=18095 -Dspring.profiles.active=dev"')
r2, notes2 = services._windows_fork_retry_command(base, 2,
                                                  [("server.port", "18095")])
print(u"重试命令(2.x)：%s" % r2)
check(u"2.x 重试命令带上了 fork=false", u"spring-boot.run.fork=false" in r2)
check(u"2.x 重试命令把端口同步到应用参数",
      u"--server.port=18095" in r2)
check(u"2.x 重试命令把 profile 也救回来了",
      u"--spring.profiles.active=dev" in r2)
r3, _ = services._windows_fork_retry_command(base, 3, [("server.port", "18095")])
check(u"3.x 不重试", r3 == u"")
r0, _ = services._windows_fork_retry_command(base, 0, [("server.port", "18095")])
check(u"认不出版本时照旧重试", bool(r0))

print(u"")
if fails:
    print(u"失败 %d 项：%s" % (len(fails), u"、".join(fails)))
    sys.exit(1)
print(u"全部通过")
