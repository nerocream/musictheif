"""OpenAI Responses wire format with a user-owned endpoint and model routing.

No default endpoint or model, no implicit provider fallback, no redirects, and
no raw request/response logging. Transport and provider errors are redacted.
"""
from dataclasses import asdict,dataclass,replace
from pathlib import Path
import base64
import http.client
import json
import os
import re
import ssl
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit, urlunsplit,parse_qsl,unquote

import credentials
from engine import DATA

SETTINGS=DATA/'preferences'/'responses.json'
MAX_RESPONSE=2*1024*1024


class APIError(ValueError):
    pass


def _credential_like(value):
    return bool(re.search(r'(?i)(?:^|[/?&=\s])(?:sk-|bearer\s+|(?:api[-_]?key|access[-_]?token)[=:]|gh[pousr]_|github_pat_)',value))


@dataclass(frozen=True)
class Settings:
    endpoint:str=''
    model:str=''
    enabled:bool=True
    auth:str='bearer'
    frequency:str='auto'
    request_limit:int=8
    timeout:int=25

    def validate(self):
        if self.auth not in ('bearer','api-key','none') or self.frequency not in ('auto','scene'):
            raise APIError('请选择支持的鉴权方式和调用时机。')
        if not isinstance(self.enabled,bool) or not isinstance(self.model,str) or not isinstance(self.endpoint,str):
            raise APIError('接口配置格式有误。')
        if type(self.request_limit) is not int or not 1<=self.request_limit<=100:
            raise APIError('每个任务的请求上限应为 1 到 100。')
        if type(self.timeout) is not int or not 3<=self.timeout<=180:
            raise APIError('超时时间应为 3 到 180 秒。')
        model=self.model.strip()
        if _credential_like(model):
            raise APIError('模型标识看起来像密钥，请只在密钥框里填写凭据。')
        if len(model)>300 or any(not c.isprintable() for c in model):
            raise APIError('请检查模型或部署标识。')
        url=self.endpoint.strip()
        if url:
            url=endpoint_url(url)
        return replace(self,endpoint=url,model=model)


def endpoint_url(value):
    try:
        u=urlsplit(value)
        _=u.port
        if not u.hostname or u.username is not None or u.password is not None or u.fragment:
            raise ValueError
        if (not value.isascii() or re.search(r'[\s\\\x00-\x1f]',value) or
                _credential_like(unquote(value)) or 'sk-proj-' in value.lower()):
            raise ValueError
        if u.scheme!='https' and not (u.scheme=='http' and u.hostname in ('127.0.0.1','localhost','::1')):
            raise APIError('请使用 HTTPS 地址。HTTP 只适用于本机测试。')
        query=parse_qsl(u.query,keep_blank_values=True)
        if len(query)>1 or any(k!='api-version' or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}',v) for k,v in query):
            raise APIError('请将鉴权信息填在密钥栏，地址只支持 api-version 查询参数。')
        path=u.path.rstrip('/') or '/v1'
        if path.endswith('/chat/completions'):
            raise APIError('此处使用 Responses 协议，请填写基础地址或以 /responses 结尾的地址。')
        if not path.endswith('/responses'):
            path+='/responses'
        return urlunsplit((u.scheme,u.netloc,path,u.query,''))
    except APIError:
        raise
    except (ValueError,TypeError):
        raise APIError('请检查 API 地址，不要在地址中填写账号或密钥。') from None


def read_settings(path=None):
    p=Path(path or SETTINGS)
    if not p.is_file():
        # A clean data directory must not inherit a credential stored by a
        # different installation in the same Windows account.
        return Settings(enabled=False)
    try:
        return Settings(**json.loads(p.read_text(encoding='utf8'))).validate()
    except (ValueError,TypeError,OSError,RecursionError):
        raise APIError('无法读取云端配置，请在设置页重新保存。') from None


def save_settings(settings,key='',path=None):
    item=settings.validate()
    if key:
        if not item.endpoint or item.auth=='none':
            raise APIError('保存密钥前请填写服务地址并选择鉴权方式。')
        _check_secret(key)
        if (key==item.model or len(key)>=8 and
                (key in unquote(item.endpoint) or key in item.model)):
            raise APIError('密钥只能填写在密钥栏，请检查接口地址和模型标识。')
    p=Path(path or SETTINGS)
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=None
    try:
        with NamedTemporaryFile(mode='w',encoding='utf8',dir=p.parent,delete=False) as file:
            tmp=Path(file.name)
            json.dump(asdict(item),file,ensure_ascii=False,indent=2)
        if key:credentials.store_key(item.endpoint,key)
        os.replace(tmp,p)
    finally:
        if tmp is not None:tmp.unlink(missing_ok=True)
    return item


def _check_secret(key):
    if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise APIError('缺少有效的 API 密钥，请到设置中填写。')


def _answer(resp):
    if not isinstance(resp,dict) or resp.get('error') or resp.get('status','completed')!='completed':
        raise APIError('云端响应未完成，已忽略本次结果。')
    parts=[]
    for msg in resp.get('output') or []:
        if isinstance(msg,dict) and msg.get('type')=='message':
            for c in msg.get('content',[]):
                if isinstance(c,dict) and c.get('type')=='output_text' and isinstance(c.get('text'),str):
                    parts.append(c['text'])
    out=''.join(parts) or resp.get('output_text')
    if not isinstance(out,str):
        raise APIError('接口未返回可读的 Responses 文本，请检查协议与图片输入能力。')
    out=out.strip()
    if out.startswith('```') and out.endswith('```'):
        out=re.sub(r'^```(?:json)?\s*','',out[:-3],flags=re.I)
    try:
        parsed=json.loads(out)
        if not isinstance(parsed,dict):
            raise ValueError
    except (ValueError,RecursionError):
        raise APIError('接口未返回单个有效的 JSON 结果。') from None
    usage=resp.get('usage')
    stats={k:usage[k] for k in ('input_tokens','output_tokens','total_tokens')
           if isinstance(usage,dict) and type(usage.get(k))==int and usage[k]>=0}
    return parsed,stats


def _decode(data,mime):
    if 'text/event-stream' in mime:
        for line in data.decode('utf8').splitlines():
            if line.startswith('data:') and line[5:].strip()!='[DONE]':
                event=json.loads(line[5:])
                if event.get('type')=='response.completed':
                    return event.get('response')
        raise APIError('接口未返回完整的 Responses 事件。')
    return json.loads(data)


class Client:
    def __init__(self,settings,key=None):
        self.cfg=settings.validate()
        if not self.cfg.endpoint:
            raise APIError('尚未填写云端 API 地址。')
        self.headers={'Content-Type':'application/json','Accept':'application/json'}
        if self.cfg.auth!='none':
            secret=key or credentials.read_key(self.cfg.endpoint)
            _check_secret(secret)
            if self.cfg.auth=='api-key':
                self.headers['api-key']=secret
            else:
                self.headers['Authorization']='Bearer '+secret

    def _request(self,payload=None):
        u=urlsplit(self.cfg.endpoint)
        action='POST' if payload is not None else 'GET'
        path=u.path if payload is not None else u.path.removesuffix('/responses')+'/models'
        if u.query:
            path+='?'+u.query
        transport=http.client.HTTPSConnection if u.scheme=='https' else http.client.HTTPConnection
        conn=transport(u.hostname,u.port,timeout=self.cfg.timeout)
        try:
            raw=None if payload is None else json.dumps(payload,ensure_ascii=False).encode('utf8')
            conn.request(action,path,body=raw,headers=self.headers)
            res=conn.getresponse()
            status=res.status
            if not 200<=status<300:
                if 300<=status<400:
                    raise APIError('接口要求重定向，已停止。请填写最终地址。')
                hint={400:'请检查模型标识、路由以及图像输入支持。',
                      401:'密钥无效或已过期。',403:'无权使用该接口或模型。',
                      404:'请检查服务地址、部署路径与模型标识。',
                      413:'服务端不接受此图片大小。',422:'请核对 Responses 格式和模型参数。',
                      429:'服务忙或配额不足，请稍后再试。'}.get(status,'服务暂时不可用。')
                raise APIError(f'云端请求未成功（HTTP {status}）。{hint}')
            data=res.read(MAX_RESPONSE+1)
            if len(data)>MAX_RESPONSE:
                raise APIError('响应过大，已忽略。')
            return _decode(data,res.getheader('Content-Type',''))
        except APIError:
            raise
        except TimeoutError:
            raise APIError('云端请求超时。') from None
        except ssl.SSLError:
            raise APIError('无法验证服务证书，请检查 HTTPS 配置。') from None
        except (OSError,http.client.HTTPException):
            raise APIError('无法连接 API，请检查接口地址与网络。') from None
        except (ValueError,AttributeError,RecursionError,TypeError):
            raise APIError('云端响应格式不符合 Responses 协议。') from None
        finally:
            conn.close()

    def models(self):
        data=self._request()
        if not isinstance(data,dict) or not isinstance(data.get('data'),list):
            raise APIError('接口未提供可用的模型列表，也可以手动输入或由接口路由。')
        secret=self.headers.get('api-key') or self.headers.get('Authorization','').removeprefix('Bearer ')
        return sorted({m['id'] for m in data['data'] if isinstance(m,dict)
                       and isinstance(m.get('id'),str) and 0<len(m['id'])<=300 and m['id'].isprintable()
                       and not _credential_like(m['id']) and not (secret and secret in m['id'])})

    def ask(self,prompt,images):
        if urlsplit(self.cfg.endpoint).hostname=='api.openai.com' and not self.cfg.model:
            raise APIError('OpenAI 官方接口需要模型标识。请先从模型列表选择或自行填写。')
        content=[dict(type='input_text',text=prompt)]
        for jpg in images:
            uri='data:image/jpeg;base64,'+base64.b64encode(jpg).decode('ascii')
            content.append(dict(type='input_image',image_url=uri))
        body=dict(input=[dict(role='user',content=content)],store=False,stream=False)
        if self.cfg.model:
            body['model']=self.cfg.model
        try:
            return _answer(self._request(body))
        except (TypeError,AttributeError,KeyError):
            raise APIError('接口未返回预期的图像分析结果。') from None

    def check(self):
        # No user media in the connection test. Randomize a visible marker to
        # distinguish a working image model from an endpoint echoing a prompt.
        import secrets
        from io import BytesIO
        from PIL import Image,ImageDraw
        n=secrets.choice([2,3,4,5])
        img=Image.new('RGB',(512,200),'white')
        d=ImageDraw.Draw(img)
        for i in range(n):
            x=256+(2*i-n+1)*47
            d.ellipse((x-32,68,x+32,132),fill='black')
        buf=BytesIO()
        img.save(buf,'JPEG',quality=90)
        res,stats=self.ask('Count the black circles in this picture. Return only JSON {"count": integer}.',
                           [buf.getvalue()])
        if res.get('count')!=n:
            raise APIError('接口已连接，但未通过测试图识别。请检查模型是否支持图像输入。')
        return stats
