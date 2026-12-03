import { backend, failure, GatewayError, noStore, readLimited } from "../../../lib/backend";
import { groupRequest, resultSchema, submissionSchema } from "../../../lib/contracts";

export async function POST(request: Request) {
  try {
    // Next.js may construct request.url with its internal listening hostname.
    // Host is the browser's actual destination; do not trust X-Forwarded-Host.
    const internal = new URL(request.url);
    const destination = new URL(`${internal.protocol}//${request.headers.get("host") || internal.host}`);
    if (request.headers.get("origin") !== destination.origin) {
      throw new GatewayError(403, "只接受同源页面提交。");
    }
    if (!request.headers.get("content-type")?.startsWith("application/json")) {
      throw new GatewayError(415, "请提交 JSON 格式病例。");
    }
    const parsed = submissionSchema.safeParse(await readLimited(request, 128 * 1024));
    if (!parsed.success) throw new GatewayError(422, "病例格式无效，请检查编码、完整性标记与数值。");
    const input = groupRequest(parsed.data);
    const result = resultSchema.parse(await backend("/v1/group", input));
    if (result.system !== input.system || result.package_revision !== input.package_revision ||
        result.artifact_hash !== input.artifact_hash || result.execution_mode !== "research") {
      throw new GatewayError(502, "返回结果与请求的规则包或执行模式不一致。");
    }
    return Response.json(result, { headers: noStore });
  } catch (error) { return failure(error); }
}
