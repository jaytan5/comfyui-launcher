import json
import time
import urllib.request

BASE = 'http://127.0.0.1:8190'


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=8) as response:
        return json.load(response)


token = get('/api/bootstrap')['token']


def post(path, body):
    request = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'X-Launcher-Token': token, 'Origin': BASE})
    with urllib.request.urlopen(request, timeout=8) as response:
        return json.load(response)


def job(path):
    identifier = post(path, {})['job_id']
    previous = None
    for _ in range(260):
        data = get('/api/status')
        record = next(j for j in data['jobs'] if j['id'] == identifier)
        if record['status'] != previous:
            print(path, record['status'], flush=True)
            previous = record['status']
        if record['status'] == 'error':
            raise RuntimeError(record['error'])
        if record['status'] == 'success':
            return record['result']
        time.sleep(1)
    raise RuntimeError('Timed out')


diagnosis = job('/api/diagnose')
print(json.dumps({'python': diagnosis['python'], 'gpu': diagnosis['gpu'],
                  'core_issues': [c for c in diagnosis['checks'] if not c['ok']],
                  'pip_ok': diagnosis['pip_ok'], 'pip_output': diagnosis['pip_output']}, ensure_ascii=False), flush=True)
result = job('/api/start')
print(json.dumps(result), flush=True)
with urllib.request.urlopen(result['url'] + '/system_stats', timeout=8) as response:
    print(json.dumps({'comfyui_verified': 'system' in json.load(response)}), flush=True)
# A stop/start cycle verifies process ownership without running a generation.
print(json.dumps(job('/api/stop')), flush=True)
print(json.dumps(job('/api/start')), flush=True)
