"""Single-owner password verifier shared by the local enrolment and web worker."""
import hashlib
import hmac
import json
import os
import re
import unicodedata

SCHEME='scrypt-17-8-1-v1'

def valid_name(s):
    if not isinstance(s,str) or not 2<=len(s)<=32:return False
    for c in s:
        if c.isascii() and (c.isalnum() or c in '_.-'):continue
        if unicodedata.name(c,'').startswith(('CJK UNIFIED IDEOGRAPH','CJK COMPATIBILITY IDEOGRAPH')):continue
        return False
    return True

def valid_password(s):
    return isinstance(s,str) and 15<=len(s)<=128 and all(unicodedata.category(c) not in ('Cc','Cs') for c in s)

def compute(username,password,salt):
    if not valid_name(username) or not valid_password(password):raise ValueError('Bad account format')
    # One verifier covers both the case-sensitive name and the password. No
    # reusable password or cleartext account name needs to be stored remotely.
    payload=json.dumps([username,password],ensure_ascii=False,separators=(',',':')).encode('utf8')
    return hashlib.scrypt(payload,salt=salt,n=1<<17,r=8,p=1,maxmem=192*1024*1024,dklen=32)

def enroll(username,password):
    salt=os.urandom(24)
    return {'version':SCHEME,'salt':salt.hex(),'verifier':compute(username,password,salt).hex()}

def valid_record(obj):
    return (isinstance(obj,dict) and set(obj)=={'version','salt','verifier'} and obj['version']==SCHEME
            and isinstance(obj['salt'],str) and re.fullmatch('[0-9a-f]{48}',obj['salt']) is not None
            and isinstance(obj['verifier'],str) and re.fullmatch('[0-9a-f]{64}',obj['verifier']) is not None)

def verify(record,username,password):
    if not valid_record(record) or not valid_name(username) or not valid_password(password):return False
    actual=compute(username,password,bytes.fromhex(record['salt']))
    return hmac.compare_digest(actual,bytes.fromhex(record['verifier']))
