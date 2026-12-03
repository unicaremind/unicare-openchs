"""Ephemeral synthetic package for browser tests; never a production launcher."""
import tempfile

from openchs_http import serve
from test_openchs_http import OpenCHSHttpContractTests


if __name__ == '__main__':
    with tempfile.TemporaryDirectory(prefix='openchs-browser-synthetic-') as directory:
        path, _ = OpenCHSHttpContractTests().make_package(directory)
        serve(path, host='127.0.0.1', port=18080)
