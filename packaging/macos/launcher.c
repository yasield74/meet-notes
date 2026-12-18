// MeetNotes.app/Contents/MacOS/MeetNotes: runs the bundled Python *in this process*, so macOS sees
// one app (MeetNotes) for the Dock, the menu bar and the Microphone / Screen Recording permissions.
// The audio helper it starts is a child of this process, so its permission is MeetNotes' too.
// Built by scripts/build_mac.sh:  clang -O2 -o MeetNotes launcher.c
#include <dlfcn.h>
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int (*py_main_fn)(int, char **);

static void fail(const char *what, const char *detail) {
    char cmd[PATH_MAX * 2];
    fprintf(stderr, "MeetNotes: %s %s\n", what, detail ? detail : "");
    snprintf(cmd, sizeof cmd,
             "/usr/bin/osascript -e 'display alert \"MeetNotes can't start\" message \"%s. Please rebuild "
             "or reinstall MeetNotes.\" as critical' >/dev/null 2>&1", what);
    system(cmd);
    exit(1);
}

int main(int argc, char **argv) {
    char exe[PATH_MAX], real[PATH_MAX], buf[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0 || !realpath(exe, real)) fail("Can't find itself", NULL);

    // real = <app>/Contents/MacOS/MeetNotes
    char macos[PATH_MAX], contents[PATH_MAX], app[PATH_MAX];
    strlcpy(buf, real, sizeof buf);    strlcpy(macos, dirname(buf), sizeof macos);
    strlcpy(buf, macos, sizeof buf);   strlcpy(contents, dirname(buf), sizeof contents);
    strlcpy(buf, contents, sizeof buf); strlcpy(app, dirname(buf), sizeof app);

    char home[PATH_MAX], python[PATH_MAX], lib[PATH_MAX];
    snprintf(home, sizeof home, "%s/Resources/python", contents);
    snprintf(python, sizeof python, "%s/bin/python3", home);
    snprintf(lib, sizeof lib, "%s/lib/libpython3.12.dylib", home);

    setenv("PYTHONHOME", home, 1);
    setenv("PYTHONEXECUTABLE", python, 1);   // sys.executable: a real interpreter for any subprocess
    setenv("PYTHONNOUSERSITE", "1", 1);      // ignore packages in the user's own Python
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);  // don't write into the signed bundle (it's precompiled)
    setenv("MEETNOTES_LAUNCHER", app, 1);
    unsetenv("PYTHONPATH");

    void *py = dlopen(lib, RTLD_NOW | RTLD_GLOBAL);
    if (!py) fail("The bundled Python is missing", dlerror());
    py_main_fn py_main = (py_main_fn)dlsym(py, "Py_BytesMain");
    if (!py_main) fail("The bundled Python is broken", dlerror());

    // python -m meetnotes.ui.app <args>, dropping the -psn_ argument old macOS versions add
    char **args = calloc((size_t)argc + 4, sizeof *args);
    int n = 0;
    args[n++] = python;
    args[n++] = "-m";
    args[n++] = "meetnotes.ui.app";
    for (int i = 1; i < argc; i++)
        if (strncmp(argv[i], "-psn_", 5) != 0) args[n++] = argv[i];
    args[n] = NULL;
    return py_main(n, args);
}
