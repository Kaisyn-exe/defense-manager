/*
 * 原生 macOS arm64 启动器（ROUND-10 内部测试包）
 *
 * 职责：
 * 1. 通过 _NSGetExecutablePath 解析自身在 .app 包内的真实位置（支持任意中文/空格/移动后的目录）；
 * 2. 以完全隔离模式（PyConfig isolated）加载包内嵌入式 Python 3.12 框架与只读业务资源，
 *    不依赖宿主机 Python、Homebrew、仓库路径或 PYTHONPATH；
 * 3. 禁止在只读 .app 包内写入 __pycache__（write_bytecode = 0）；
 * 4. 启动 Contents/Resources/app/boot_packaged.py 并完整转发命令行参数（--self-check 等）。
 */

#include <Python.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int dirname_n(const char *path, int levels, char *out, size_t out_sz) {
    char buf[PATH_MAX];
    if (strlen(path) >= sizeof(buf)) {
        return -1;
    }
    strcpy(buf, path);
    for (int i = 0; i < levels; i++) {
        char *slash = strrchr(buf, '/');
        if (!slash) {
            return -1;
        }
        if (slash == buf) {
            buf[1] = '\0';
        } else {
            *slash = '\0';
        }
    }
    if (strlen(buf) >= out_sz) {
        return -1;
    }
    strcpy(out, buf);
    return 0;
}

static int join_path(const char *base, const char *rel, char *out, size_t out_sz) {
    int n = snprintf(out, out_sz, "%s/%s", base, rel);
    return (n > 0 && (size_t)n < out_sz) ? 0 : -1;
}

int main(int argc, char **argv) {
    char raw_exe[PATH_MAX];
    uint32_t size = sizeof(raw_exe);
    if (_NSGetExecutablePath(raw_exe, &size) != 0) {
        fprintf(stderr, "无法解析程序路径\n");
        return 10;
    }
    char resolved_exe[PATH_MAX];
    if (!realpath(raw_exe, resolved_exe)) {
        fprintf(stderr, "无法规范化程序路径\n");
        return 10;
    }

    /* resolved_exe = <App>.app/Contents/MacOS/答辩管理 -> Contents = dirname_n(..., 2) */
    char contents_dir[PATH_MAX];
    if (dirname_n(resolved_exe, 2, contents_dir, sizeof(contents_dir)) != 0) {
        fprintf(stderr, "应用包结构异常（缺少 Contents 目录）\n");
        return 10;
    }

    char py_home[PATH_MAX];
    char py_stdlib[PATH_MAX];
    char py_dynload[PATH_MAX];
    char app_root[PATH_MAX];
    char res_dir[PATH_MAX];
    char site_dir[PATH_MAX];
    char boot_script[PATH_MAX];

    if (join_path(contents_dir, "Resources/python_home", py_home, sizeof(py_home)) != 0 ||
        join_path(py_home, "lib/python3.12", py_stdlib, sizeof(py_stdlib)) != 0 ||
        join_path(py_home, "lib/python3.12/lib-dynload", py_dynload, sizeof(py_dynload)) != 0 ||
        join_path(contents_dir, "Resources/app", app_root, sizeof(app_root)) != 0 ||
        join_path(app_root, "resources", res_dir, sizeof(res_dir)) != 0 ||
        join_path(app_root, "site-packages", site_dir, sizeof(site_dir)) != 0 ||
        join_path(app_root, "boot_packaged.py", boot_script, sizeof(boot_script)) != 0) {
        fprintf(stderr, "应用路径超出系统限制\n");
        return 10;
    }

    /* 彻底清除外部 Python 环境变量，确保不借用宿主机开发环境 */
    unsetenv("PYTHONPATH");
    unsetenv("PYTHONHOME");
    unsetenv("PYTHONSTARTUP");
    unsetenv("VIRTUAL_ENV");

    setenv("DEFENSE_MANAGER_PACKAGED", "1", 1);
    setenv("DEFENSE_MANAGER_BUNDLE_ROOT", app_root, 1);
    setenv("DEFENSE_MANAGER_RESOURCE_DIR", res_dir, 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("PYTHONNOUSERSITE", "1", 1);

    PyStatus status;
    PyPreConfig preconfig;
    PyPreConfig_InitIsolatedConfig(&preconfig);
    preconfig.utf8_mode = 1;
    status = Py_PreInitialize(&preconfig);
    if (PyStatus_Exception(status)) {
        Py_ExitStatusException(status);
        return 10;
    }

    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.write_bytecode = 0;
    config.user_site_directory = 0;
    config.site_import = 0;
    config.use_environment = 0;
    config.parse_argv = 0;

    status = PyConfig_SetBytesString(&config, &config.program_name, resolved_exe);
    if (PyStatus_Exception(status)) goto fail;

    status = PyConfig_SetBytesString(&config, &config.home, py_home);
    if (PyStatus_Exception(status)) goto fail;

    config.module_search_paths_set = 1;
    const char *search_paths[] = {app_root, site_dir, py_stdlib, py_dynload};
    for (int i = 0; i < 4; i++) {
        wchar_t *wpath = Py_DecodeLocale(search_paths[i], NULL);
        if (!wpath) {
            fprintf(stderr, "无法解码模块搜索路径\n");
            PyConfig_Clear(&config);
            return 10;
        }
        status = PyWideStringList_Append(&config.module_search_paths, wpath);
        PyMem_RawFree(wpath);
        if (PyStatus_Exception(status)) goto fail;
    }

    /* 将 argv 传入 Python（argv[0] = boot_script, 其余保持不变） */
    char **py_argv = (char **)calloc((size_t)argc + 1, sizeof(char *));
    if (!py_argv) {
        PyConfig_Clear(&config);
        return 10;
    }
    py_argv[0] = boot_script;
    for (int i = 1; i < argc; i++) {
        py_argv[i] = argv[i];
    }
    status = PyConfig_SetBytesArgv(&config, argc, py_argv);
    free(py_argv);
    if (PyStatus_Exception(status)) goto fail;

    status = PyConfig_SetBytesString(&config, &config.run_filename, boot_script);
    if (PyStatus_Exception(status)) goto fail;

    status = Py_InitializeFromConfig(&config);
    if (PyStatus_Exception(status)) goto fail;
    PyConfig_Clear(&config);

    return Py_RunMain();

fail:
    PyConfig_Clear(&config);
    if (PyStatus_IsExit(status)) {
        return status.exitcode;
    }
    Py_ExitStatusException(status);
    return 10;
}
