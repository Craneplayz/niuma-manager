"""Web Push configuration, subscription validation and RFC 8291/8292 transport."""
import base64
import json
import os
import re
from functools import lru_cache
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
from pywebpush import WebPushException, webpush
import requests

import runtime_environment

def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def decode(text, size):
    if not isinstance(text, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', text) or len(text) != (size * 8 + 5) // 6:
        raise ValueError('推送密钥格式无效，请重新连接本机')
    value = base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))
    if len(value) != size or encode(value) != text:
        raise ValueError('推送密钥格式无效，请重新连接本机')
    return value


@lru_cache(maxsize=1)
def _configuration(encoded, subject):
    if not re.fullmatch(r'mailto:[^\s@]+@[^\s@]+|https://[^\s/#?]+(?:/[^\s]*)?', subject):
        return None
    try:
        private = ec.derive_private_key(int.from_bytes(decode(encoded, 32), 'big'), ec.SECP256R1())
    except ValueError:
        return None
    public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return Vapid(private_key=private), encode(public), subject


def configuration():
    if os.getenv('NIUMA_PUSH_ENABLED') == '1':
        return _configuration(os.getenv('NIUMA_VAPID_PRIVATE_KEY', ''), os.getenv('NIUMA_VAPID_SUBJECT', ''))


def allowed(uid):
    return runtime_environment.environment() == 'production' or uid in os.getenv('NIUMA_PUSH_TEST_USERS', '').split()


def subscription(value):
    if not isinstance(value, dict):
        raise ValueError('缺少浏览器订阅')
    endpoint = value.get('endpoint')
    if not isinstance(endpoint, str) or len(endpoint) > 2048 or not endpoint.isascii() or re.search(r'[\s\\\x00-\x1f\x7f]', endpoint):
        raise ValueError('浏览器订阅地址无效')
    url = urlsplit(endpoint)
    host = url.hostname or ''
    supported = (host in {'fcm.googleapis.com', 'updates.push.services.mozilla.com', 'web.push.apple.com'}
                 or host.endswith(('.push.services.mozilla.com', '.push.apple.com', '.notify.windows.com')))
    if (not supported or url.scheme != 'https' or url.netloc != host or not url.path.strip('/')
            or url.fragment):
        raise ValueError('此浏览器的推送服务尚未支持，请尝试其他浏览器')
    keys = value.get('keys')
    if not isinstance(keys, dict):
        raise ValueError('缺少浏览器订阅密钥')
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(keys.get('p256dh'), 65))
    decode(keys.get('auth'), 16)
    expiry = value.get('expirationTime')
    if expiry is not None and (type(expiry) not in (int, float) or not 0 < expiry <= 8640000000000000):
        raise ValueError('浏览器订阅有效期无效')
    return {'endpoint': endpoint, 'keys': {key: keys[key] for key in ('p256dh', 'auth')}, 'expirationTime': expiry}


class ProviderSession(requests.Session):
    def request(self, method, url, **kwargs):
        # Registration is restricted to push providers. Keep the same boundary on redirects.
        kwargs['allow_redirects'] = False
        return super().request(method, url, **kwargs)


def send(value, ticket, ttl, config):
    private, _, subject = config
    try:
        with ProviderSession() as session:
            response = webpush(subscription_info=value, data=json.dumps({'id': ticket}), vapid_private_key=private,
                               vapid_claims={'sub': subject}, content_encoding='aes128gcm', ttl=min(ttl, 28 * 86400),
                               headers={'Urgency': 'normal', 'Topic': ticket}, timeout=6, requests_session=session)
            return response.status_code
    except WebPushException as error:
        return error.response.status_code if error.response is not None else 503
    except requests.RequestException:
        return 503


if __name__ == '__main__':
    # Operators redirect the generated private value into their environment's private file.
    key = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
    print('NIUMA_VAPID_PRIVATE_KEY=' + encode(key.to_bytes(32, 'big')))
