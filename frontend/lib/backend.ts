// This module is only imported by server Route Handlers.
export class GatewayError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function readLimited(response: Response | Request, limit: number): Promise<unknown> {
  if (!response.body) throw new GatewayError(422, "请求或响应为空");
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) {
        await reader.cancel();
        throw new GatewayError(413, "数据超过大小限制");
      }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  try { return JSON.parse(Buffer.concat(chunks).toString("utf8")); }
  catch { throw new GatewayError(422, "数据不是有效 JSON"); }
}

export async function backend(path: "/v1/package" | "/v1/group", body?: unknown): Promise<unknown> {
  const origin = process.env.OPENCHS_API_URL || "http://127.0.0.1:8080";
  let response: Response;
  try {
    response = await fetch(new URL(path, origin), {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store", signal: AbortSignal.timeout(30_000), redirect: "error",
    });
    if (!response.ok) {
      const messages: Record<number, string> = {
        409: "规则包身份或执行条件不匹配，请刷新规则包后重试。",
        422: "后端拒绝了输入，请检查病例字段。",
      };
      throw new GatewayError(messages[response.status] ? response.status : 502,
        messages[response.status] || "分组服务执行失败，请检查后端服务。");
    }
    return await readLimited(response, 2 * 1024 * 1024);
  } catch (error) {
    if (error instanceof GatewayError) throw error;
    throw new GatewayError(503, "分组服务暂时不可用，请检查连接后重试。");
  }
}

export const noStore = { "Cache-Control": "no-store" };
export function failure(error: unknown) {
  return Response.json({ error: error instanceof GatewayError ? error.message : "服务响应不符合约定，请检查后端版本。" },
    { status: error instanceof GatewayError ? error.status : 502, headers: noStore });
}
