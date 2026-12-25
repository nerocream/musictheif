using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using System.Reflection;
using System.Collections.Generic;
// Product and version attributes come from app/product.py at build time.
internal static class Entry
{
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern IntPtr LoadLibraryEx(string name, IntPtr file, UInt32 flags);
    [DllImport("kernel32.dll", CharSet=CharSet.Ansi, ExactSpelling=true)]
    private static extern IntPtr GetProcAddress(IntPtr module,string name);
    [DllImport("shell32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string appID);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate int PyMain(int argc,IntPtr argv);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    private delegate void SetWString(IntPtr value);
    private static T Function<T>(IntPtr dll, string name) where T:class
    {
        IntPtr p=GetProcAddress(dll,name);
        if(p==IntPtr.Zero) throw new InvalidOperationException("应用组件不匹配，请重新安装。");
        return Marshal.GetDelegateForFunctionPointer(p,typeof(T)) as T;
    }
    [STAThread]
    private static int Main(string[] args)
    {
        string here=AppDomain.CurrentDomain.BaseDirectory;
        string root=here;
        string py=Path.Combine(root,"runtime");
        string exe=Path.Combine(py,"pythonw.exe");
        string work=Environment.GetEnvironmentVariable("PIANOSCORE_DATA");
        string profile=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string local=Path.Combine(profile,Identity.Id);
        string old=Path.Combine(profile,"ShiPu");
        // Continue using an established independent installation's library.
        // A clean install never looks for a development folder next to itself.
        if(!Directory.Exists(local) && (Directory.Exists(Path.Combine(old,"output")) ||
            File.Exists(Path.Combine(old,"preferences","desktop.json")))) local=old;
#if WORKSPACE
        if(!Directory.Exists(py)) {
            string link=Path.Combine(here,"library.path");
            if(!File.Exists(Path.Combine(root,"app","gui.py")) && File.Exists(link)) {
                try {
                    string target=File.ReadAllText(link).Trim();
                    if(!Path.IsPathRooted(target) || !File.Exists(Path.Combine(target,Identity.Name+".exe")) ||
                       !File.Exists(Path.Combine(target,"app","worker.py")) ||
                       !File.Exists(Path.Combine(target,"config","components.json"))) throw new IOException();
                    root=Path.GetFullPath(target);
                } catch(Exception) {
                    MessageBox.Show("找不到关联的工作区，请恢复原文件夹或安装独立版。",Identity.Name);
                    return 2;
                }
            }
            py=Path.Combine(root,@"tools\python\cpython-3.11.18-windows-x86_64-none");
            exe=Path.Combine(root,@".venv\Scripts\pythonw.exe");
            if(String.IsNullOrEmpty(work)) work=root;
        }
#endif
        if(String.IsNullOrEmpty(work)) work=local;
        try {
            string ui=Path.Combine(root,"app","gui.py");
            if(!File.Exists(ui) || !File.Exists(exe) || !File.Exists(Path.Combine(py,"python311.dll"))) {
                MessageBox.Show("未找到完整运行环境。请保留应用文件夹的全部内容，或使用安装程序。",Identity.Name);
                return 2;
            }
            Environment.SetEnvironmentVariable("PIANOSCORE_DATA",work);
            Environment.SetEnvironmentVariable("QT_PLUGIN_PATH",null);
            Environment.SetEnvironmentVariable("QML2_IMPORT_PATH",null);
            Environment.SetEnvironmentVariable("QML_IMPORT_PATH",null);
            Environment.SetEnvironmentVariable("QT_QPA_PLATFORM_PLUGIN_PATH",null);
            Directory.SetCurrentDirectory(root);
            SetCurrentProcessExplicitAppUserModelID(Identity.Id+".Piano.Studio");
            IntPtr dll=LoadLibraryEx(Path.Combine(py,"python311.dll"),IntPtr.Zero,8U);
            if(dll==IntPtr.Zero) throw new InvalidOperationException("无法加载 64 位运行环境。请检查安装文件。");
            Function<SetWString>(dll,"Py_SetPythonHome")(Marshal.StringToHGlobalUni(py));
            Function<SetWString>(dll,"Py_SetProgramName")(Marshal.StringToHGlobalUni(exe));
            List<string> list=new List<string>{exe,"-I","-B","-X","utf8",ui};
            list.AddRange(args);
            IntPtr argv=Marshal.AllocHGlobal((list.Count+1)*IntPtr.Size);
            for(int i=0;i<list.Count;++i) {
                Marshal.WriteIntPtr(argv,i*IntPtr.Size,Marshal.StringToHGlobalUni(list[i]));
            }
            Marshal.WriteIntPtr(argv,list.Count*IntPtr.Size,IntPtr.Zero);
            return Function<PyMain>(dll,"Py_Main")(list.Count,argv);
        } catch(Exception ex) {
            MessageBox.Show("无法启动工作台。"+ex.Message,Identity.Name,MessageBoxButtons.OK,MessageBoxIcon.Error);
            return 1;
        }
    }
}
