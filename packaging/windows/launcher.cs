// MeetNotes.exe: starts the bundled Python (python\pythonw.exe) with the app, passing its arguments on.
// Built by scripts/build_windows.ps1 with the C# compiler that ships with Windows (.NET Framework 4).
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("MeetNotes")]
[assembly: System.Reflection.AssemblyProduct("MeetNotes")]

static class Launcher
{
    static string Quote(string a)
    {
        if (a.Length > 0 && a.IndexOfAny(new[] { ' ', '\t', '"' }) < 0) return a;
        var sb = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in a)
        {
            if (c == '\\') { slashes++; continue; }
            sb.Append('\\', c == '"' ? slashes * 2 + 1 : slashes);
            slashes = 0;
            sb.Append(c);
        }
        sb.Append('\\', slashes * 2).Append('"');
        return sb.ToString();
    }

    [STAThread]
    static int Main(string[] args)
    {
        string exe = Process.GetCurrentProcess().MainModule.FileName;
        string dir = Path.GetDirectoryName(exe);
        string python = Path.Combine(dir, "python", "pythonw.exe");
        if (!File.Exists(python))
        {
            MessageBox.Show("MeetNotes is incomplete: " + python + " is missing. Please reinstall it.",
                            "MeetNotes", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        var cmd = new StringBuilder("-m meetnotes.ui.app");
        foreach (string a in args) cmd.Append(' ').Append(Quote(a));
        var psi = new ProcessStartInfo(python, cmd.ToString());
        psi.UseShellExecute = false;
        psi.WorkingDirectory = dir;
        psi.EnvironmentVariables["MEETNOTES_LAUNCHER"] = exe;
        psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";  // ignore packages in the user's own Python
        psi.EnvironmentVariables.Remove("PYTHONPATH");
        psi.EnvironmentVariables.Remove("PYTHONHOME");
        Process.Start(psi);
        return 0;
    }
}
