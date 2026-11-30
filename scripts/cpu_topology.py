"""Select at most four allowed logical CPUs on distinct physical cores."""
import os
from pathlib import Path
import psutil


def physical_core_cpus(limit=4):
    allowed=psutil.Process().cpu_affinity()
    groups=[]
    if os.name=='nt':
        import ctypes
        from ctypes import wintypes
        class Info(ctypes.Structure):
            _fields_=[('mask',ctypes.c_size_t),('relation',wintypes.DWORD),('data',ctypes.c_byte*16)]
        f=ctypes.windll.kernel32.GetLogicalProcessorInformation
        n=wintypes.DWORD();f(None,ctypes.byref(n));buf=ctypes.create_string_buffer(n.value)
        if not f(buf,ctypes.byref(n)):raise ctypes.WinError()
        for i in range(n.value//ctypes.sizeof(Info)):
            row=Info.from_buffer_copy(buf,i*ctypes.sizeof(Info))
            if row.relation==0:groups.append([c for c in allowed if row.mask & (1<<c)])
    else:
        by_core={}
        for cpu in allowed:
            p=Path('/sys/devices/system/cpu')/('cpu'+str(cpu))/'topology'
            if not (p/'core_id').exists():return allowed[:limit]
            key=((p/'physical_package_id').read_text().strip(),(p/'core_id').read_text().strip())
            by_core.setdefault(key,[]).append(cpu)
        groups=list(by_core.values())
    selected=[min(group) for group in groups if group][:limit]
    if len(selected)<min(limit,len(allowed)):
        selected += [c for c in allowed if c not in selected][:limit-len(selected)]
    assert len(selected)<=limit and set(selected)<=set(allowed)
    return selected
