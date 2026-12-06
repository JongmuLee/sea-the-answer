const uploadPaths = new Set(['/api/document-extractions/upload', '/api/backups/upload']);

export async function POST(request) {
  const { pathname } = request.nextUrl;
  if (!uploadPaths.has(pathname)) return new Response(null, { status: 404 });
  const headers = new Headers();
  for (const name of ['content-type', 'content-length', 'cookie', 'origin', 'x-haedap-token', 'x-haedap-identity']) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  headers.set('x-forwarded-host', request.headers.get('host') || request.nextUrl.host);
  headers.set('x-forwarded-proto', request.headers.get('x-forwarded-proto') || request.nextUrl.protocol.slice(0, -1));
  try {
    const origin = process.env.HAEDAP_API_ORIGIN || 'http://127.0.0.1:8000';
    const upstream = await fetch(new URL(pathname, origin), {
      method: 'POST', headers, body: request.body, duplex: 'half', redirect: 'manual', cache: 'no-store',
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(600000)]),
    });
    return new Response(upstream.body, { status: upstream.status, headers: upstream.headers });
  } catch {
    return Response.json({ error: { code: 'NETWORK', message: '파일을 서버로 전송하지 못했습니다.' } }, { status: 502 });
  }
}
