"""Explicit PS5Upload pairing, without replacing the helper or client identity."""
import re
import socket
import threading
from datetime import datetime, timezone
from urllib.parse import urlencode


class ConsoleConnectionError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class ConsoleConnection:
    def __init__(self, app, validate_address, safe_error, probe=None):
        self.app = app
        self.validate = validate_address
        self.safe_error = safe_error
        self.probe = probe or self._tcp
        self.lock = threading.Lock()
        # Written/read under app.control_lock. The installer checks this before
        # persisting install_attempted, closing the pairing/install TOCTOU gap.
        self.mutating = False

    @staticmethod
    def _tcp(address, port):
        try:
            with socket.create_connection((address, port), timeout=1):
                return True
        except OSError:
            return False

    def _guard(self):
        if any(j['phase'] == 'installing' or (j.get('install_attempted') and j.get('installation_verified') is not True)
               for j in self.app.db.items('jobs')):
            raise ConsoleConnectionError('存在进行中或结果未确认的安装，请先核验安装结果再配对或更换主机', 409)

    def _snapshot(self, address, pairing=None):
        saved = self.app.db.setting('ps5_addr', '')
        result = {'address': address, 'saved_address': saved, 'saved': bool(address and address == saved),
                  'checked_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                  'engine': {'online': False, 'version': None},
                  'tcp': {'helper': None, 'loader': None}, 'helper': {'responding': None},
                  'pairing': {'state': 'none'}, 'readiness': {'ready': False, 'detail': '请先输入 PS5 局域网 IP'},
                  'ready': False}
        try:
            version = self.app.engine.version()
            result['engine'] = {'online': True, 'version': version.get('version')}
        except Exception as exc:
            result['engine']['error'] = self.safe_error(exc)
            result['readiness']['detail'] = 'NAS 上的安装引擎未就绪，请稍后重试'
            return result
        if not address:
            return result
        address = self.validate(address)
        result['tcp'] = {'helper': self.probe(address, 9120), 'loader': self.probe(address, 9021)}
        try:
            identity = self.app.engine.request('/api/ava1/console?' + urlencode({'addr': address}), timeout=5)
            if (not isinstance(identity, dict) or not isinstance(identity.get('key'), str)
                    or not re.fullmatch(r'[0-9a-fA-F]{64}', identity['key'])):
                raise ConsoleConnectionError('Helper 未返回可核验的主机身份', 502)
            result['helper'] = {'responding': True, 'console_name': identity.get('console_name') or identity.get('name')}
        except Exception as exc:
            result['helper'] = {'responding': False, 'error': self.safe_error(exc)}
            result['readiness']['detail'] = 'PS5Upload Helper 未响应，请确认 PS5 已开机并加载 Helper'
            return result
        try:
            pair = pairing if pairing is not None else self.app.engine.request('/api/ava1/pairing?' + urlencode({'addr': address}), timeout=5)
            if not isinstance(pair, dict) or pair.get('error'):
                raise ConsoleConnectionError('安装引擎未返回有效配对状态', 502)
            state = pair.get('state', 'none')
            if state not in {'none', 'code', 'accepted', 'wrong_code', 'closed', 'blocked', 'wrong_console'}:
                raise ConsoleConnectionError('安装引擎返回未知配对状态', 502)
            result['pairing'] = {'state': state, 'console_name': pair.get('console_name')}
            if state == 'accepted':
                ready = self.app.engine.readiness(address)
                result['readiness'] = {'ready': ready.get('ready') is True,
                    'detail': self.safe_error(ready.get('detail') or ('安装服务已就绪' if ready.get('ready') is True else '已配对，正在等待安装服务'))}
                result['ready'] = result['readiness']['ready']
            else:
                result['readiness']['detail'] = {
                    'none': '尚未配对，请点击开始配对', 'code': '请在 PS5 屏幕查看配对码并输入',
                    'wrong_code': '配对码不正确，请重新输入 PS5 当前显示的六位数字',
                    'closed': '主机未开放新设备配对，请从已有可信客户端允许新设备后重试',
                    'blocked': '主机暂时拒绝配对，请从已有可信客户端检查配对设置',
                    'wrong_console': '主机身份与已保存记录不一致，请核对地址，未覆盖原有配对',
                }[state]
        except Exception as exc:
            result['pairing']['error'] = self.safe_error(exc)
            result['readiness']['detail'] = self.safe_error(exc)
        return result

    def action(self, action, data=None):
        data = {} if data is None else data
        if not isinstance(data, dict):
            raise ConsoleConnectionError('连接参数必须是 JSON 对象')
        allowed = {'address', 'code'} if action == 'confirm' else {'address'}
        if set(data) - allowed:
            raise ConsoleConnectionError('包含不支持的连接参数')
        address = data.get('address', self.app.db.setting('ps5_addr', ''))
        if action != 'status' or address:
            address = self.validate(address)
        if action not in {'status', 'check', 'pair', 'confirm', 'cancel', 'save'}:
            raise ConsoleConnectionError('连接操作不存在', 404)
        if action == 'confirm' and (not isinstance(data.get('code'), str) or not re.fullmatch(r'[0-9]{6}', data['code'])):
            raise ConsoleConnectionError('配对码应为 PS5 屏幕显示的六位数字')
        if not self.lock.acquire(blocking=False):
            raise ConsoleConnectionError('正在检查或配对，请等待当前操作结束', 409)
        try:
            if action in {'status', 'check'}:
                return self._snapshot(address)
            # Protect mutations against another saved-address edit. Network I/O
            # uses a separate lock so downloads and job polling keep progressing.
            with self.app.control_lock:
                self._guard()
                original = self.app.db.setting('ps5_addr', '')
                self.mutating = action in {'pair', 'confirm', 'cancel'}
            pair = None
            if action in {'pair', 'confirm', 'cancel'}:
                payload = {'addr': address}
                if action == 'confirm':
                    payload['code'] = data['code']
                route = 'start' if action == 'pair' else action
                try:
                    pair = self.app.engine.request('/api/ava1/pairing/' + route, payload, timeout=12)
                except Exception:
                    # Do not echo the one-time PIN through a raw engine error.
                    raise ConsoleConnectionError('配对请求结果未确认，请检查当前连接状态；未自动重复提交', 502) from None
                if action == 'cancel':
                    pair = None
            result = self._snapshot(address, pairing=pair)
            if action == 'save':
                if result['readiness']['ready'] is not True:
                    raise ConsoleConnectionError(result['readiness']['detail'] or '主机尚未就绪，未保存', 409)
                with self.app.control_lock:
                    self._guard()
                    if self.app.db.setting('ps5_addr', '') != original:
                        raise ConsoleConnectionError('主机设置已被其他操作修改，请重新检测', 409)
                    self.app.db.set_setting('ps5_addr', address)
                    self.app.status_cache = (0, None)
                result.update(saved=True, saved_address=address)
            return result
        finally:
            with self.app.control_lock:
                self.mutating = False
            self.lock.release()
