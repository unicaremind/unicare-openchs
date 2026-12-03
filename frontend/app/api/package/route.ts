import { backend, failure, noStore } from "../../../lib/backend";
import { packageSchema } from "../../../lib/contracts";

export const dynamic = "force-dynamic";
export async function GET() {
  try { return Response.json(packageSchema.parse(await backend("/v1/package")), { headers: noStore }); }
  catch (error) { return failure(error); }
}
