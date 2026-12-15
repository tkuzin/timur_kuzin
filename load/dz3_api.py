"""Use the same server command in both images, optionally logging SQL for the probe."""
import logging
import os
import sys

sys.path.insert(0, '/srv')

import uvicorn

if __name__ == '__main__':
    logging.basicConfig()
    if os.getenv('DZ3_LOG_SQL') == '1':
        logging.getLogger('sqlalchemy.engine').setLevel(logging.INFO)
    uvicorn.run('app.main:app', host='0.0.0.0', port=8082, workers=int(os.getenv('API_WORKERS', '1')))
