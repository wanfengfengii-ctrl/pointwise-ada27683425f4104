import http.client
import json
from urllib.parse import urlsplit


class PeerUnavailable(Exception):
    pass


def peer_post(peer_url: str, path: str, payload: dict) -> tuple[int, dict]:
    target = urlsplit(peer_url)
    if target.scheme != 'http' or not target.hostname or target.port is None:
        raise PeerUnavailable('peer-url must be an http root with an explicit port')
    connection = http.client.HTTPConnection(
        target.hostname, target.port, timeout=10,
    )
    try:
        connection.request(
            'POST',
            path,
            body=json.dumps(payload).encode('utf-8'),
            headers={'Content-Type': 'application/json'},
        )
        with connection.getresponse() as response:
            data = response.read()
            return response.status, json.loads(data.decode('utf-8'))
    except (OSError, http.client.HTTPException, UnicodeError, ValueError) as error:
        raise PeerUnavailable('peer desk could not be reached') from error
    finally:
        connection.close()
