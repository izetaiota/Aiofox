import asyncio
import ssl
import httpx

from anti_header import Headers
from anti_useragent.utils.cipers import generate_cipher


class HttpxDownloadHandler:

    def __init__(self, settings, crawler):
        self.settings = settings
        self.crawler = crawler
        self.context = None

    @classmethod
    def from_settings(cls, settings, crawler):
        return cls(settings, crawler)

    @classmethod
    def from_crawler(cls, crawler):
        return cls.from_settings(crawler.settings, crawler)

    async def download_request(self, request, spider):
        headers = request.headers
        if isinstance(headers, Headers):
            headers = headers.to_unicode_dict()
        httpx_client_session = {}

        # Configure TLS settings if needed
        if request.meta.get('TLS_CIPHERS') or self.settings.get('TLS_CIPHERS'):
            try:
                self.context = ssl.create_default_context()
                self.context.set_ciphers(generate_cipher())
                httpx_client_session['verify'] = self.context
            except Exception as e:
                self.logger.warning(f"Error configuring TLS for {request.url}: {str(e)}")

        # Configure proxy if specified (httpx >= 0.28 uses `proxy` or `mounts`)
        proxy = request.meta.get("proxy")
        if proxy:
            if isinstance(proxy, dict):
                httpx_client_session['mounts'] = {
                    scheme: httpx.AsyncHTTPTransport(proxy=url) if isinstance(url, str) else url
                    for scheme, url in proxy.items()
                }
            else:
                httpx_client_session['proxy'] = proxy
            self.logger.debug(f"Using proxy {proxy} for: {request.url}")

        if request.cookies:
            httpx_client_session['cookies'] = dict(request.cookies)

        # Prepare request arguments
        session_kwargs = {
            'timeout': self.settings.get('DOWNLOAD_TIMEOUT'),
            'headers': headers,
            'follow_redirects': True,
        }
        if request.json is not None:
            session_kwargs['json'] = request.json
        elif request.body:
            if isinstance(request.body, dict):
                session_kwargs['data'] = request.body
            else:
                session_kwargs['content'] = request.body

        try:
            async with httpx.AsyncClient(**httpx_client_session) as session:
                response = await session.request(request.method, request.url, **session_kwargs)
                content = await response.aread()

            return self.di.get("response")(
                str(response.url),
                status=response.status_code,
                headers=response.headers,
                body=content,
                cookies=response.cookies,
                _response=response)

        except httpx.TimeoutException as e:
            self.logger.warning(f"Request to {request.url} timed out: {str(e)}")
            raise self.di.get("exceptions").TimeoutError(f"Request to {request.url} timed out") from e

        except httpx.RequestError as e:
            self.logger.warning(f"Request to {request.url} failed: {str(e)}")
            raise self.di.get("exceptions").ConnectionError(f"Request to {request.url} failed: {str(e)}") from e

        except Exception as e:
            self.logger.error(f"Unexpected error when downloading {request.url}: {str(e)}")
            raise self.di.get("exceptions").DownloadError(f"Unexpected error: {str(e)}") from e

    async def close(self):
        await asyncio.sleep(0.1)
