"""Small stdlib HTTP adapter for the UniCareOS OpenCHS backend.

The adapter owns transport concerns only. Package loading and grouping remain
in ``load_package``; the configured package is loaded once at startup and is
never selected by request data.
"""
import argparse
from copy import deepcopy
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

from bounded_json import JSONBudget, bounded_json_loads
from load_package import CaseInputError, _group_loaded, load_package
from production_admission import check_loaded_admission
from request_io import check_request_object
from runtime import MAX_TRACE_EVENTS


MAX_BODY_BYTES = 2 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]
REQUEST_SCHEMA = json.loads((ROOT / 'schemas/unicare-grouper-api.schema.json').read_text(encoding='utf-8'))
REQUEST_VALIDATOR = Draft202012Validator(REQUEST_SCHEMA, format_checker=FormatChecker())


class RequestError(ValueError):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def _error(status, code):
    return {'ok': False, 'error': code}


class OpenCHSService:
    def __init__(self, package_path, *, registered_fact_providers=(), evidence_dir=None):
        self.package_path = str(package_path)
        self.loaded = load_package(package_path, registered_fact_providers)
        self.manifest = self.loaded['manifest']
        # The package is immutable for this process, so evaluate independent
        # production evidence once. Research execution remains available even
        # when production admission is blocked.
        self.production_admission = check_loaded_admission(self.loaded, evidence_dir=evidence_dir)

    def package_info(self):
        """Public identity of the loaded snapshot, never a caller-selected path."""
        return deepcopy({
            'system': self.manifest['system'],
            'version': self.manifest['rule_version'],
            'package_revision': self.manifest['package_revision'],
            'artifact_hash': self.loaded['artifact_hash'],
            'dictionary_systems': self.manifest['code_dictionary_systems'],
            'dictionary_versions': self.manifest['code_dictionary_versions'],
            'production_ready': self.manifest.get('production_ready', False),
            'production_admitted': self.production_admission['admitted'],
        })

    def handle(self, payload, *, route_system=None):
        if type(payload) is not dict:
            raise RequestError('request body must be an object')
        error = next(REQUEST_VALIDATOR.iter_errors(payload), None)
        if error is not None:
            raise RequestError('invalid grouper request: ' + error.message)
        if route_system is not None and payload['system'] != route_system:
            raise RequestError('request system conflicts with route', 422)
        manifest = self.manifest
        if payload['system'] != manifest['system']:
            raise RequestError('requested system does not match configured package', 409)
        if payload['package_revision'] != manifest['package_revision']:
            raise RequestError('package revision does not match configured package', 409)
        if payload['artifact_hash'] != self.loaded['artifact_hash']:
            raise RequestError('artifact hash does not match configured package', 409)
        if payload['mode'] == 'production' and not self.production_admission['admitted']:
            raise RequestError('configured package is not admitted for production', 409)
        for name in ('diagnosis', 'procedure'):
            if payload['dictionary_systems'][name] != manifest['code_dictionary_systems'][name]:
                raise RequestError('dictionary system does not match configured package', 409)
            if payload['dictionary_versions'][name] != manifest['code_dictionary_versions'][name]:
                raise RequestError('dictionary version does not match configured package', 409)
        try:
            check_request_object(payload['case'], source='case')
            if payload.get('context') is not None:
                check_request_object(payload['context'], source='context')
            result = _group_loaded(self.loaded, payload['case'], mode=payload['mode'],
                                   context=payload.get('context'),
                                   trace_limit=payload.get('trace_limit', MAX_TRACE_EVENTS))
        except CaseInputError:
            return self._result(status='invalid_input', group=None, candidates=[],
                                 reason_codes=['CASE_INPUT_INVALID'], missing_paths=[],
                                 execution_mode=payload['mode'])
        except ValueError as exc:
            raise RequestError(str(exc), 409)
        return self._result(status=result['status'], group=result['group'],
                            candidates=result['details'].get('candidates', []),
                            reason_codes=result['reason_codes'],
                            missing_paths=result['details'].get('missing_paths', []),
                            trace=result['trace'], trace_truncated=result['trace_truncated'],
                            hierarchy={key: result['details'][key] for key in ('mdc', 'adrg')
                                       if key in result['details']},
                            execution_mode=payload['mode'])

    def _result(self, *, status, group, candidates, reason_codes, missing_paths,
                trace=None, trace_truncated=False, execution_mode, hierarchy=None):
        # Transport metadata only; the SDK independently pins its request mode.
        result = {'ok': True, 'system': self.manifest['system'], 'status': status,
                'group': group, 'candidates': candidates, 'reason_codes': reason_codes,
                'missing_paths': missing_paths, 'trace': trace or [],
                'trace_truncated': trace_truncated,
                'execution_mode': execution_mode,
                'package_revision': self.manifest['package_revision'],
                'artifact_hash': self.loaded['artifact_hash'], 'backend': 'openchs'}
        if self.manifest['system'] == 'DRG':
            result['hierarchy'] = hierarchy or {}
        return result


def _read_body(handler):
    raw_length = handler.headers.get('Content-Length')
    try:
        length = int(raw_length) if raw_length is not None else -1
    except ValueError:
        raise RequestError('invalid Content-Length') from None
    if length < 0 or length > MAX_BODY_BYTES:
        raise RequestError('request body exceeds limit')
    data = handler.rfile.read(length)
    if len(data) != length:
        raise RequestError('incomplete request body')
    try:
        return bounded_json_loads(data, source='http request', budget=JSONBudget(max_tokens=100_000))
    except ValueError as exc:
        raise RequestError(str(exc)) from None


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'OpenCHS/1'

        def _write(self, status, body):
            data = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == '/v1/package':
                self._write(200, service.package_info())
                return
            if self.path == '/healthz':
                self._write(200, {'ok': True, 'backend': 'openchs', 'system': service.manifest['system'],
                                  'package_revision': service.manifest['package_revision'],
                                  'artifact_hash': service.loaded['artifact_hash']})
                return
            self._write(404, _error(404, 'not_found'))

        def do_POST(self):
            if self.path not in ('/v1/group', '/v1/drg/group', '/v1/dip/group'):
                self._write(404, _error(404, 'not_found'))
                return
            try:
                payload = _read_body(self)
                route_system = {'/v1/drg/group': 'DRG', '/v1/dip/group': 'DIP'}.get(self.path)
                result = service.handle(payload, route_system=route_system)
            except RequestError as exc:
                self._write(exc.status, _error(exc.status, str(exc)))
                return
            self._write(200, result)

        def log_message(self, *_args):
            return

    return Handler


def serve(package_path, host='127.0.0.1', port=8080, *, registered_fact_providers=(), evidence_dir=None):
    service = OpenCHSService(package_path, registered_fact_providers=registered_fact_providers, evidence_dir=evidence_dir)
    server = ThreadingHTTPServer((host, port), make_handler(service))
    server.serve_forever()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('package')
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8080)
    parser.add_argument('--fact-provider', action='append', default=[])
    parser.add_argument('--evidence-dir')
    args = parser.parse_args()
    serve(args.package, args.host, args.port, registered_fact_providers=args.fact_provider, evidence_dir=args.evidence_dir)


if __name__ == '__main__':
    main()
