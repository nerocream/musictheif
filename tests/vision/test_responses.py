"""Contract tests for Responses using loopback only, no external API or real secrets."""
import base64
import json
import sys
from dataclasses import replace
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import cv2
import numpy as np
ROOT=Path(__file__).resolve().parents[2]
if 'responses' not in sys.modules:
    sys.path.insert(0,str(ROOT/'app'))
from responses import Settings,APIError,Client,save_settings,read_settings,endpoint_url
from vision.cloud import VisionCloud,_boxes


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        self.server.urls.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"from-user"},{"id":"gateway-B"}]}')
    def do_POST(self):
        self.server.urls.append(self.path)
        payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.bodies.append(payload)
        self.server.auth_seen.append((self.headers.get('Authorization'),self.headers.get('api-key')))
        data=self.server.answer
        if data=='picture':
            url=payload['input'][0]['content'][1]['image_url']
            raw=base64.b64decode(url.split(',')[1])
            pic=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_GRAYSCALE)
            n=cv2.connectedComponents((pic<60).astype('uint8'))[0]-1
            data=dict(count=n)
        if data=='keyboard':
            data=dict(scene='physical',boxes=[[0,280,1000,890]])
        if data=='visibility':
            data=dict(visibility='crossing')
        entry={'status':'completed','output':[dict(type='reasoning'),dict(type='message',content=[
            dict(type='output_text',text=json.dumps(data))])],
             'usage':{'input_tokens':105,'output_tokens':26,'total_tokens':131}}
        self.send_response(self.server.code)
        if self.server.code==307:
            self.send_header('Location',self.server.url+'/other')
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps(entry).encode())


class Mock:
    def __enter__(self):
        server=self.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server.url='http://127.0.0.1:'+str(server.server_address[1])
        server.urls=[]
        server.auth_seen=[]
        server.bodies=[]
        server.answer='picture'
        server.code=200
        self.thread=Thread(target=server.serve_forever,kwargs={'poll_interval':.03},daemon=True)
        self.thread.start()
        return server
    def __exit__(self,*args):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()


class Responses(unittest.TestCase):
    def test_responses(self):
        with Mock() as mock:
            cfg=Settings(endpoint=mock.url)
            client=Client(cfg,'test-only')
            self.assertEqual(client.models(),['from-user','gateway-B'])
            self.assertEqual(client.check()['total_tokens'],131)
            self.assertNotIn('model',mock.bodies[0])
            self.assertFalse(mock.bodies[0]['store'])
            item=mock.bodies[0]['input'][0]['content']
            self.assertEqual([x['type'] for x in item],['input_text','input_image'])
            self.assertTrue(item[1]['image_url'].startswith('data:image/jpeg;base64,'))
            client=Client(replace(cfg,endpoint=mock.url+'/custom/responses?api-version=1',
                                  auth='api-key',model='from-user'),'only-local')
            client.check()
            self.assertEqual(mock.bodies[-1]['model'],'from-user')
            self.assertEqual(mock.urls,['/v1/models','/v1/responses','/custom/responses?api-version=1'])
            self.assertEqual(mock.auth_seen,[('Bearer test-only',None),(None,'only-local')])

    def test_settings(self):
        for x in ['http://example.org','https://u:p@example.org','https://example.org/?api_key=test',
                  'https://bad.test/v1/chat/completions','file:///folder','https://x#token']:
            with self.assertRaises(APIError):endpoint_url(x)
        with TemporaryDirectory() as folder:
            p=Path(folder)/'config.json'
            with patch('credentials.store_key') as save:
                item=save_settings(Settings(endpoint='https://a.invalid/v1',model='  '),'fake-secret',p)
                save.assert_called_once_with('https://a.invalid/v1/responses','fake-secret')
                self.assertEqual(read_settings(p),item)
                self.assertNotIn('fake-secret',p.read_text())
                self.assertEqual(item.model,'')

    def test_no_redirect_and_sanitized(self):
        with Mock() as mock:
            client=Client(Settings(endpoint=mock.url),'test-secret')
            for status in (401,403,404,429,502,307):
                mock.code=status
                with self.assertRaises(APIError) as err:client.check()
                self.assertNotIn('test-secret',str(err.exception))
            self.assertEqual(len(mock.urls),6)
            self.assertEqual(set(mock.urls),{'/v1/responses'})
            mock.code=200
            mock.answer='wrong'
            with self.assertRaises(APIError):client.check()

    def test_region_cache(self):
        img=np.zeros((640,1100,3),np.uint8)
        img[260:410]=255
        for x in range(5,1095,20):
            img[260:360,x:x+10]=0
        cal=dict(corners=[[0,260],[1099,260],[1099,410],[0,410]])
        with TemporaryDirectory() as folder,Mock() as mock:
            cfg=Settings(endpoint=mock.url,model='user-deployment',auth='none',frequency='scene',request_limit=1)
            mock.answer='keyboard'
            meta={}
            cloud=VisionCloud(meta,lambda _:None,cfg,cache=folder)
            first=cloud.regions([(0,img),(1,img)],[cal])
            self.assertTrue(first,meta)
            self.assertEqual(first,cloud.regions([(0,img),(1,img)],[cal]))
            self.assertEqual(len(mock.bodies),1)
            self.assertEqual(meta['cloud']['hits'],1)
            self.assertNotIn('data:image',next(Path(folder).glob('*.json')).read_text())
            mock.answer=dict(scene='physical',boxes=[[0,1,2000,800]])
            cloud=VisionCloud({},lambda _:None,replace(cfg,model='different-id'),cache=folder)
            self.assertFalse(cloud.regions([(0,img),(1,img)],[cal]))
            self.assertEqual(cloud.summary['status'],'failed')
            self.assertEqual(len(mock.bodies),2)

    def test_disabled_and_unconfigured(self):
        for cfg,status in [(Settings(enabled=False),'disabled'),(Settings(),'unconfigured')]:
            cloud=VisionCloud({},print,cfg)
            self.assertFalse(cloud.active)
            self.assertEqual(cloud.summary['status'],status)
            self.assertFalse(cloud.regions([],[]))

    def test_user_choice_and_credential_scope(self):
        official=Settings(endpoint='https://api.openai.com/v1/responses')
        with patch.object(Client,'_request',side_effect=AssertionError('network not allowed')):
            with self.assertRaises(APIError):
                Client(official,'loopback-only').ask('test',[])
        with patch('credentials.read_key',return_value='') as find:
            with self.assertRaises(APIError):
                Client(Settings(endpoint='https://example.invalid/v1',model='abc'))
            find.assert_called_once_with('https://example.invalid/v1/responses')
        with self.assertRaises(APIError):
            replace(official,model='sk-placeholder').validate()
        self.assertEqual(VisionCloud({},lambda _:None,official).summary['status'],'unconfigured')

    def test_automatic_privacy_limits_and_refresh(self):
        img=np.zeros((700,1024,3),np.uint8)
        img[440:590]=255
        for x in range(4,1010,22):
            img[440:520,x:x+11]=0
        cal=dict(corners=[[0,440],[1023,440],[1023,590],[0,590]])
        with TemporaryDirectory() as folder,Mock() as mock:
            cfg=Settings(endpoint=mock.url,auth='none',model='example',request_limit=1)
            mock.answer='keyboard'
            cloud=VisionCloud({},lambda _:None,cfg,cache=folder)
            self.assertEqual(cloud.regions([(0,img)],[cal]),[])
            self.assertEqual(mock.bodies,[])
            self.assertEqual(cloud.regions([(0,np.zeros_like(img))],[]),[])
            self.assertEqual(mock.bodies,[])
            cfg=replace(cfg,frequency='scene')
            cloud=VisionCloud({},lambda _:None,cfg,cache=folder)
            self.assertTrue(cloud.regions([(0,img)],[cal]))
            picture=mock.bodies[0]['input'][0]['content'][1]['image_url'].split(',')[1]
            gray=cv2.imdecode(np.frombuffer(base64.b64decode(picture),np.uint8),cv2.IMREAD_UNCHANGED)
            self.assertEqual(gray.ndim,2)
            self.assertLess(gray.shape[0],img.shape[0]//2)
            changed=img.copy()
            changed[465:520,510:550]=212
            self.assertFalse(cloud.regions([(0,changed)],[cal]))
            self.assertTrue(cloud.summary['limit_reached'])
            self.assertEqual(len(mock.bodies),1)
            new=VisionCloud({},lambda _:None,cfg,cache=folder,refresh=True)
            self.assertTrue(new.regions([(0,img)],[cal]))
            self.assertEqual(len(mock.bodies),2)
            self.assertEqual(new.summary['hits'],0)

    def test_masked_gap(self):
        result=dict(scene='physical',boxes=[[0,420,950,580]])
        with self.assertRaises(APIError):_boxes(result,[(0,100),(350,460)],1024,500)
        self.assertEqual(_boxes({'scene':'unknown'},[(0,100)],1024,500),[])

if __name__=='__main__':
    unittest.main(verbosity=2)
