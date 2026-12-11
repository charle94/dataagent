"""Start pi-data-agent web UI."""
from __future__ import annotations

import argparse
import os

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    # Do not print secrets
    print('DEEPSEEK_API_KEY configured:', bool(os.environ.get('DEEPSEEK_API_KEY')))
    print('Listening on http://%s:%s' % (args.host, args.port))
    uvicorn.run('pi_data_agent.web.app:app', host=args.host, port=args.port, reload=False, log_level='info')


if __name__ == '__main__':
    main()
