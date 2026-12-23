#!/bin/bash
# 生成 dist/远征助手.app：原生 Mach-O 嵌入 Python 启动器，双击即可打开图形界面。
# 进程直接以 dist/远征助手.app/Contents/MacOS/launcher 运行，macOS 权限弹窗、
# 隐私设置列表与程序坞均识别为「远征助手」。assets/icon.icns 存在时用作应用图标。
# 代码、配置和虚拟环境仍在本目录（.venv、gui.py、config.json、logs/），请勿移动或删除本目录。
set -euo pipefail
cd "$(dirname "$0")"
PROJ="$(pwd)"
APP="dist/远征助手.app"
BUNDLE_ID="local.wsgr.expedition-helper"

VENV_PY="$PROJ/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  echo "缺少 .venv，请先创建虚拟环境并安装依赖（见 README.md）" >&2
  exit 1
fi
if ! "$VENV_PY" -c 'import AppKit, ApplicationServices, Quartz, Vision, cv2, numpy' 2>/dev/null; then
  echo "依赖没有装好，请先运行 .venv/bin/pip install -r requirements.txt（见 README.md）" >&2
  exit 1
fi
if [ ! -f "$PROJ/config.json" ]; then
  echo "缺少 config.json，请先运行 cp config.example.json config.json（见 README.md）" >&2
  exit 1
fi
if [ ! -f "$PROJ/gui.py" ]; then
  echo "缺少 gui.py，无法打包" >&2
  exit 1
fi
if ! command -v clang >/dev/null 2>&1; then
  echo "缺少 clang（Xcode Command Line Tools），无法编译原生启动器" >&2
  exit 1
fi

# 从 .venv 提取精确的 Python.framework 路径、头文件和 sys.path（确保 ABI 与架构一致）
PY_INFO="$("$VENV_PY" -c '
import json, os, platform, sys, sysconfig
base = sys.base_prefix
inc = sysconfig.get_config_var("INCLUDEPY")
fw_dir = os.path.dirname(os.path.dirname(base))  # .../Python.framework
fw_bin = os.path.join(base, "Python")
real_base = os.path.realpath(base)
paths = [os.path.abspath(".")]
for p in sys.path:
    if p and os.path.exists(p):
        # Homebrew 的实际目录带小版本号，升级后会被删掉；改用不随版本变化的路径
        ap = os.path.abspath(p).replace(real_base, base)
        if ap not in paths:
            paths.append(ap)
print(json.dumps({
    "arch": platform.machine(),
    "base_prefix": base,
    "include": inc,
    "fw_bin": fw_bin,
    "fw_rpath": base,
    "sys_paths": paths,
}, ensure_ascii=False))
')"

ARCH="$("$VENV_PY" -c 'import json,sys; print(json.loads(sys.argv[1])["arch"])' "$PY_INFO")"
PY_INC="$("$VENV_PY" -c 'import json,sys; print(json.loads(sys.argv[1])["include"])' "$PY_INFO")"
PY_FW_BIN="$("$VENV_PY" -c 'import json,sys; print(json.loads(sys.argv[1])["fw_bin"])' "$PY_INFO")"
PY_RPATH="$("$VENV_PY" -c 'import json,sys; print(json.loads(sys.argv[1])["fw_rpath"])' "$PY_INFO")"

if [ ! -f "$PY_INC/Python.h" ] || [ ! -f "$PY_FW_BIN" ]; then
  echo "找不到 Python.framework 头文件或动态库：$PY_INC / $PY_FW_BIN" >&2
  exit 1
fi

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>远征助手</string>
  <key>CFBundleDisplayName</key><string>远征助手</string>
  <key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
  <key>CFBundleVersion</key><string>1.1</string>
  <key>CFBundleShortVersionString</key><string>1.1</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>launcher</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppleEventsUsageDescription</key><string>用于将最小化的游戏窗口还原到前台。</string>
</dict>
</plist>
PLIST

# 生成隔离模式嵌入 Python 的原生 C 启动器源码
TMP_SRC="$(mktemp "${TMPDIR:-/tmp}/wsgr-launcher.XXXXXX")"
trap 'rm -f "$TMP_SRC"' EXIT

"$VENV_PY" - "$TMP_SRC" "$PROJ" "$VENV_PY" "$PY_INFO" <<'PYGEN'
import json, sys

out_c, proj, venv_py, info_json = sys.argv[1:5]
info = json.loads(info_json)

def c_str(s: str) -> str:
    # 用 UTF-8 字节转义，确保中文和空格在任意编译器区域设置下都无损。
    # 八进制最多读三位；十六进制会把后面的数字和 a～f 也读进去（如「项目2」）
    raw = s.encode("utf-8")
    escaped = "".join(
        chr(b) if 32 <= b < 127 and chr(b) not in ('"', '\\') else f"\\{b:03o}"
        for b in raw
    )
    return f'"{escaped}"'

paths_init = ",\n    ".join(c_str(p) for p in info["sys_paths"])
code = f'''#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

static const char *PROJ_DIR = {c_str(proj)};
static const char *GUI_SCRIPT = {c_str(proj + "/gui.py")};
static const char *LOG_DIR = {c_str(proj + "/logs")};
static const char *LOG_FILE = {c_str(proj + "/logs/gui-stdout.log")};
static const char *VENV_PY = {c_str(venv_py)};
static const char *PY_HOME = {c_str(info["base_prefix"])};
static const char *SYS_PATHS[] = {{
    {paths_init}
}};

static void redirect_logs(void) {{
    mkdir(LOG_DIR, 0755);
    int fd = open(LOG_FILE, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {{
        dup2(fd, STDOUT_FILENO);
        dup2(fd, STDERR_FILENO);
        if (fd > STDERR_FILENO) close(fd);
    }}
}}

int main(int argc, char **argv) {{
    (void)argc;
    (void)argv;
    redirect_logs();
    if (chdir(PROJ_DIR) != 0) {{
        perror("chdir");
        return 1;
    }}
    if (access(GUI_SCRIPT, R_OK) != 0) {{
        fprintf(stderr, "missing gui.py\\n");
        return 1;
    }}

    PyStatus status;
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.isolated = 1;
    config.use_environment = 0;
    config.user_site_directory = 0;
    config.safe_path = 1;
    config.site_import = 1;
    config.module_search_paths_set = 1;

    status = PyConfig_SetBytesString(&config, &config.program_name, VENV_PY);
    if (PyStatus_Exception(status)) goto fail;
    status = PyConfig_SetBytesString(&config, &config.executable, VENV_PY);
    if (PyStatus_Exception(status)) goto fail;
    status = PyConfig_SetBytesString(&config, &config.home, PY_HOME);
    if (PyStatus_Exception(status)) goto fail;

    size_t npaths = sizeof(SYS_PATHS) / sizeof(SYS_PATHS[0]);
    for (size_t i = 0; i < npaths; ++i) {{
        wchar_t *wpath = Py_DecodeLocale(SYS_PATHS[i], NULL);
        if (!wpath) {{
            fprintf(stderr, "Py_DecodeLocale failed\\n");
            PyConfig_Clear(&config);
            return 1;
        }}
        status = PyWideStringList_Append(&config.module_search_paths, wpath);
        PyMem_RawFree(wpath);
        if (PyStatus_Exception(status)) goto fail;
    }}

    char *py_argv[] = {{ (char *)GUI_SCRIPT }};
    status = PyConfig_SetBytesArgv(&config, 1, py_argv);
    if (PyStatus_Exception(status)) goto fail;

    status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) {{
        Py_ExitStatusException(status);
    }}

    FILE *fp = fopen(GUI_SCRIPT, "rb");
    if (!fp) {{
        perror("fopen gui.py");
        Py_FinalizeEx();
        return 1;
    }}
    int rc = PyRun_SimpleFileEx(fp, GUI_SCRIPT, 1);
    if (Py_FinalizeEx() < 0) {{
        return 120;
    }}
    return rc == 0 ? 0 : 1;

fail:
    PyConfig_Clear(&config);
    Py_ExitStatusException(status);
    return 1;
}}
'''
with open(out_c, "w", encoding="utf-8") as f:
    f.write(code)
PYGEN

clang -O2 -Wall -Wextra -arch "$ARCH" \
  -I"$PY_INC" \
  -x c "$TMP_SRC" -x none \
  "$PY_FW_BIN" \
  -Wl,-rpath,"$PY_RPATH" \
  -o "$APP/Contents/MacOS/launcher"
chmod +x "$APP/Contents/MacOS/launcher"

if [ -f "assets/icon.icns" ]; then
  cp "assets/icon.icns" "$APP/Contents/Resources/icon.icns"
  /usr/libexec/PlistBuddy -c "Add :CFBundleIconFile string icon" "$APP/Contents/Info.plist"
fi

# 使用固定标识符进行签名并严格验签；验签失败立即中止构建
codesign --force --deep --identifier "$BUNDLE_ID" -s - "$APP"
codesign --verify --deep --strict "$APP"

echo "已生成并验签原生应用：${PROJ}/${APP}（架构：${ARCH}，Bundle ID：${BUNDLE_ID}）"
