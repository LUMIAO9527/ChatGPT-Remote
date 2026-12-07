"""Serve only the review files. This never starts the Windows Agent."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

parser=argparse.ArgumentParser()
parser.add_argument('--host',default='127.0.0.1')
parser.add_argument('--port',type=int,default=4173)
parser.add_argument('--strictPort',action='store_true')
args=parser.parse_args()
root=Path(__file__).resolve().parents[1]
class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        path = urlsplit(self.path).path
        allowed = {'/': '/ChatGPT-Remote-Preview.html',
                   '/ChatGPT-Remote-Preview.html': '/ChatGPT-Remote-Preview.html',
                   '/ChatGPT-Remote-Native-Preview.html': '/ChatGPT-Remote-Native-Preview.html'}
        if path not in allowed:
            self.send_error(404)
            return
        self.path=allowed[path]
        super().do_GET()
    def log_message(self,*args):pass
server=ThreadingHTTPServer((args.host,args.port),partial(Handler,directory=str(root)))
print(f'Review server listening on port {args.port}',flush=True)
server.serve_forever()
