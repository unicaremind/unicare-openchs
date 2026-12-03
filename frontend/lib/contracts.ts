import { z } from "zod";

const identity = z.object({ diagnosis: z.string().min(1), procedure: z.string().min(1) });
export const packageSchema = z.object({
  system: z.enum(["DRG", "DIP"]), version: z.string(),
  package_revision: z.string().min(1), artifact_hash: z.string().regex(/^[a-f0-9]{64}$/),
  dictionary_systems: identity, dictionary_versions: identity,
  production_ready: z.boolean(), production_admitted: z.boolean(),
});
export type PackageInfo = z.infer<typeof packageSchema>;
export const statusLabels = {
  grouped: "已入组", ungrouped: "未入组", excluded: "已排除",
  invalid_input: "输入无效", insufficient_data: "信息不足", ambiguous: "分组存在歧义",
} as const;
export const resultSchema = z.object({
  ok: z.literal(true), backend: z.literal("openchs"),
  system: z.enum(["DRG", "DIP"]), status: z.enum(Object.keys(statusLabels) as [keyof typeof statusLabels, ...(keyof typeof statusLabels)[]]),
  group: z.string().nullable(), candidates: z.array(z.string()),
  reason_codes: z.array(z.string()), missing_paths: z.array(z.string()),
  trace: z.array(z.object({
    sequence: z.number(), rule_id: z.string(), phase: z.string(),
    outcome: z.enum(["matched", "not_matched", "unknown", "skipped"]),
    matched: z.boolean().nullable(), reason: z.string(),
    source: z.object({ workbook: z.string(), sheet: z.string(), cells: z.array(z.string()), sha256: z.string() }),
    evidence: z.array(z.object({ case_path: z.string(), reason: z.string() })),
  })),
  trace_truncated: z.boolean(), execution_mode: z.enum(["research", "production"]),
  package_revision: z.string(), artifact_hash: z.string(),
  hierarchy: z.object({ mdc: z.string().optional(), adrg: z.string().optional() }).optional(),
}).refine(value => value.status === "grouped" ? !!value.group : value.group === null, "invalid group/status combination");
export type GroupResult = z.infer<typeof resultSchema>;

const code = z.string().min(1).max(128).regex(/^\S+$(?![\s\S])/u);
export const caseSchema = z.object({
  principal_diagnosis: code,
  secondary_diagnoses: z.array(code).nullable(), diagnoses_complete: z.boolean(),
  principal_procedure: code.nullable(), secondary_procedures: z.array(code).nullable(),
  procedures_complete: z.boolean(),
  age: z.number().int().nonnegative().nullable(), age_days: z.number().int().nonnegative().nullable(),
  birth_weight: z.number().int().nonnegative().nullable(),
  sex: z.enum(["male", "female", "other", "unknown"]),
  diagnosis_code_system: z.string().min(1), diagnosis_code_system_version: z.string().min(1),
  procedure_code_system: z.string().min(1), procedure_code_system_version: z.string().min(1),
}).strict().refine(c => !c.diagnoses_complete || c.secondary_diagnoses !== null)
  .refine(c => !c.procedures_complete || c.secondary_procedures !== null);
export const submissionSchema = z.object({
  package: packageSchema, case: caseSchema,
}).strict();

export function codes(value: string, complete: boolean): string[] | null {
  // A blank incomplete list is unknown. Preserve duplicate codes and whitespace
  // inside each code so invalid values are rejected, never silently repaired.
  if (!value) return complete ? [] : null;
  return value.split(/\r?\n|,|，/u);
}

export function groupRequest(input: z.infer<typeof submissionSchema>) {
  return {
    system: input.package.system, package_revision: input.package.package_revision,
    artifact_hash: input.package.artifact_hash,
    dictionary_systems: input.package.dictionary_systems,
    dictionary_versions: input.package.dictionary_versions,
    case: input.case, mode: "research" as const, trace_limit: 200,
  };
}
