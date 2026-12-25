"""Windows per-user generic credential. Never put the API key in a job or preferences."""
import ctypes as ct
from ctypes import wintypes as wt
import hashlib


class _Credential(ct.Structure):
    _fields_=[('Flags',wt.DWORD),('Type',wt.DWORD),('TargetName',wt.LPWSTR),
              ('Comment',wt.LPWSTR),('LastWritten',wt.FILETIME),
              ('CredentialBlobSize',wt.DWORD),('CredentialBlob',ct.POINTER(ct.c_ubyte)),
              ('Persist',wt.DWORD),('AttributeCount',wt.DWORD),('Attributes',ct.c_void_p),
              ('TargetAlias',wt.LPWSTR),('UserName',wt.LPWSTR)]


def _api():
    lib=ct.WinDLL('Advapi32.dll',use_last_error=True)
    ptr=ct.POINTER(_Credential)
    lib.CredWriteW.argtypes=[ptr,wt.DWORD]
    lib.CredReadW.argtypes=[wt.LPCWSTR,wt.DWORD,wt.DWORD,ct.POINTER(ptr)]
    lib.CredDeleteW.argtypes=[wt.LPCWSTR,wt.DWORD,wt.DWORD]
    lib.CredFree.argtypes=[ct.c_void_p]
    lib.CredFree.restype=None
    return lib


def _target(endpoint):
    return 'PianoScore/Responses/'+hashlib.sha256(endpoint.encode()).hexdigest()


def store_key(endpoint,key):
    raw=key.encode('utf-16-le')
    if not raw or len(raw)>2560:
        raise ValueError('密钥长度不符合 Windows 凭据管理器要求。')
    data=(ct.c_ubyte*len(raw)).from_buffer_copy(raw)
    val=_Credential(Type=1,TargetName=_target(endpoint),UserName='PianoScore',
                    CredentialBlobSize=len(raw),CredentialBlob=data,Persist=2)
    if not _api().CredWriteW(ct.byref(val),0):
        raise OSError('Windows 凭据管理器无法保存密钥，请检查当前账户权限。')


def _read(endpoint,*,present_only=False):
    lib=_api()
    value=ct.POINTER(_Credential)()
    if not lib.CredReadW(_target(endpoint),1,0,ct.byref(value)):
        if ct.get_last_error()==1168:
            return False if present_only else ''
        raise OSError('Windows 凭据管理器暂时无法读取密钥。')
    try:
        val=value.contents
        if present_only:
            return val.CredentialBlobSize>0
        return ct.string_at(val.CredentialBlob,val.CredentialBlobSize).decode('utf-16-le')
    finally:
        lib.CredFree(value)


def has_key(endpoint):
    """Check status without copying the secret to a Python string."""
    return _read(endpoint,present_only=True)


def read_key(endpoint):
    return _read(endpoint)


def forget_key(endpoint):
    if not _api().CredDeleteW(_target(endpoint),1,0) and ct.get_last_error()!=1168:
        raise OSError('Windows 凭据管理器无法清除该接口的密钥。')
