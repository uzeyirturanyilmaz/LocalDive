// LocalDive.exe: starts "pythonw -m localdive.app" next to this file and stays alive while it runs.
// The exe puts itself in a kill-on-close job first, so ending LocalDive.exe (Task Manager) also ends
// the whole LocalDive tree. Build: launcher\build.ps1
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

static class LocalDiveLauncher
{
    [StructLayout(LayoutKind.Sequential)]
    struct BasicLimit
    {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IoCounters { public ulong R, W, O, RT, WT, OT; }

    [StructLayout(LayoutKind.Sequential)]
    struct ExtendedLimit
    {
        public BasicLimit Basic;
        public IoCounters Io;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref ExtendedLimit info, int size);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [STAThread]
    static int Main()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string pyw = Path.Combine(root, @".venv\Scripts\pythonw.exe");
        if (!File.Exists(pyw))
        {
            MessageBox.Show("Python ortamı bulunamadı:\n" + pyw, "LocalDive", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job != IntPtr.Zero)
        {
            var info = new ExtendedLimit();
            // KILL_ON_JOB_CLOSE | BREAKAWAY_OK (for the detached model gateway).
            info.Basic.LimitFlags = 0x2000 | 0x0800;
            SetInformationJobObject(job, 9, ref info, Marshal.SizeOf(typeof(ExtendedLimit)));
            AssignProcessToJobObject(job, Process.GetCurrentProcess().Handle);
        }
        var psi = new ProcessStartInfo(pyw, "-m localdive.app")
        {
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        using (var p = Process.Start(psi))
        {
            p.WaitForExit();
            GC.KeepAlive(job);
            return p.ExitCode;
        }
    }
}
