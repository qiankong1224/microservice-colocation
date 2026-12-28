"""CPU-only text/vision API plumbing using local mock endpoints and a PNG.

Does not load or invoke a text/vision model. No provider URL or credential input
is accepted. Loopback access is explicitly scoped to this owned mock server.
"""
from email.parser import BytesParser
from email.policy import default
import hashlib
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import io
import json
from pathlib import Path
import sys
import threading
import time
import urllib.request

sys.path.insert(0,'/workspace/e2-base/deps')


def run():
    from PIL import Image,ImageStat
    import PIL
    requests=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            length=int(self.headers.get('Content-Length','0'))
            if not 1<=length<=1024*1024:self.send_error(400);return
            raw=self.rfile.read(length)
            if self.path=='/text':
                payload=json.loads(raw)
                if payload!={'operation':'sum','values':[3,5,8]}:self.send_error(400);return
                response={'mock':True,'modality':'text','answer':16,'subject':'synthetic-text-request'}
            elif self.path=='/vision':
                content_type=self.headers['Content-Type']
                if not content_type.startswith('multipart/form-data;'):self.send_error(400);return
                message=BytesParser(policy=default).parsebytes(('Content-Type: '+content_type+'\r\nMIME-Version: 1.0\r\n\r\n').encode()+raw)
                parts=list(message.iter_parts())
                if len(parts)!=1 or parts[0].get_filename()!='image.png':self.send_error(400);return
                encoded=parts[0].get_payload(decode=True)
                with Image.open(io.BytesIO(encoded)) as image:
                    image.load();means=ImageStat.Stat(image.convert('RGB')).mean
                    response={'mock':True,'modality':'vision','size':list(image.size),'mean_rgb':means,
                              'image_sha256':hashlib.sha256(encoded).hexdigest(),'subject':'synthetic-vision-request'}
            else:self.send_error(404);return
            requests.append({'path':self.path,'input_bytes':len(raw),'synthetic_only':True})
            body=json.dumps(response).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def post(path,content,content_type):
        started=time.monotonic();request=urllib.request.Request('http://127.0.0.1:'+str(server.server_port)+path,data=content,headers={'Content-Type':content_type},method='POST')
        with opener.open(request,timeout=10) as response:result=json.load(response)
        return result,(time.monotonic()-started)*1000
    try:
        text,text_ms=post('/text',json.dumps({'operation':'sum','values':[3,5,8]}).encode(),'application/json')
        if text['answer']!=16:raise ValueError('Mock text parsing failed')
        generated=io.BytesIO();Image.new('RGB',(64,64),(24,80,160)).save(generated,format='PNG');png=generated.getvalue()
        boundary='e2-controlled-multipart'
        body=('--'+boundary+'\r\nContent-Disposition: form-data; name="image"; filename="image.png"\r\nContent-Type: image/png\r\n\r\n').encode()+png+('\r\n--'+boundary+'--\r\n').encode()
        vision,vision_ms=post('/vision',body,'multipart/form-data; boundary='+boundary)
        if vision['size']!=[64,64] or vision['mean_rgb']!=[24.0,80.0,160.0] or vision['image_sha256']!=hashlib.sha256(png).hexdigest():raise ValueError('Mock vision result mismatch')
        if text['subject']==vision['subject']:raise ValueError('Synthetic request identity was not changed')
        return {'correct':True,'paid_model_calls':0,'pillow':PIL.__version__,'gpu_inference_tested':False,
                'text':text,'vision':vision,'text_roundtrip_ms':text_ms,'vision_roundtrip_ms':vision_ms,'requests':requests,
                'scope':'Same CPU sandbox; HTTP/multipart/image preprocessing/result parsing only. Synthetic request identity differs; AX identity and network policy stay fixed.'}
    finally:server.shutdown();server.server_close();thread.join(timeout=5)


if __name__=='__main__':print(json.dumps(run()),flush=True)
