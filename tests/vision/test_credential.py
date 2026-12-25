"""Write and forget one uniquely named synthetic key; never enumerate other keys."""
from pathlib import Path
import sys,uuid
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'app'))
import credentials

def verify():
    tag='http://127.0.0.1/selftest/'+uuid.uuid4().hex+'/responses'
    value=uuid.uuid4().hex
    credentials.store_key(tag,value)
    try:
        assert credentials.read_key(tag)==value
    finally:
        credentials.forget_key(tag)
    assert not credentials.read_key(tag)
    print('Windows Credential Manager round trip OK')

if __name__=='__main__':
    verify()
