"""Local entrypoint for the exact existing ACA worker build function."""
import base64
import json
import sys
from worker import run_build

if __name__=='__main__':
    req=json.loads(sys.stdin.readline())
    print(json.dumps(run_build(base64.b64decode(req['archive'],validate=True),req['java'],req['file_hashes'])))
