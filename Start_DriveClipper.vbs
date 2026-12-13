Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = dir
script = """" & dir & "\drive_clip.py"""
On Error Resume Next
sh.Run "pythonw " & script, 0, False
If Err.Number <> 0 Then
  Err.Clear
  sh.Run "pyw " & script, 0, False
  If Err.Number <> 0 Then
    Err.Clear
    sh.Run "cmd /k python " & script, 1, False
  End If
End If
