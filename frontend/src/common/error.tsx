import { z, ZodError } from "zod";

// FastAPI error with one messag
const messageErrorSchema = z.object({
  detail: z.union([z.string(), z.number()]),
  type: z.string().optional(),
});

// FastAPI 422 response: { detail: [{ loc: ["body", "field"], msg: "..." }] }
const validationErrorSchema = z.object({
  detail: z
    .array(
      z.object({
        type: z.string().optional(),
        loc: z.array(z.union([z.string(), z.number()])),
        msg: z.string(),
      }),
    )
    .nonempty(),
});

export class APIError extends Error {
  /** The HTTP status */
  public status?: number;
  public type?: string;
  public details: unknown;

  constructor(message: string) {
    super(message);
    Object.setPrototypeOf(this, APIError.prototype);
  }

  get isTemporary() {
    return this.status === undefined || this.status >= 500;
  }
}

function withType(message: string, type: string | undefined): string {
  return type ? `${message} (${type})` : message;
}

export function parseAPIError(error: unknown): APIError {
  if (error instanceof APIError) return error;

  const apiError: APIError = new APIError("Internal server error");

  if (error === null) return apiError;

  apiError.details = error;

  // plain string
  if (typeof error === "string") {
    apiError.message = error;
    return apiError;
  }

  // native JS
  if (error instanceof Error) {
    apiError.message = error.message;
    apiError.stack = error.stack;
    return apiError;
  }

  // Fetch API - FastAPI Error
  const message = messageErrorSchema.safeParse(error);
  if (message.success) {
    const { detail, type } = message.data;
    apiError.type = type;
    apiError.message = withType(String(detail), type);
    return apiError;
  }

  const validation = validationErrorSchema.safeParse(error);
  if (validation.success) {
    const [first] = validation.data.detail;
    apiError.type = first.type;
    apiError.message = withType(
      `${first.loc.at(-1)}: ${first.msg}`,
      first.type,
    );
    return apiError;
  }

  return apiError;
}

export function toAPIError(
  error: unknown,
  response: Response | undefined,
): APIError {
  const apiError = parseAPIError(error);
  apiError.status = response?.status;
  return apiError;
}

export function parseFormError(error: unknown): Record<string, unknown> {
  if (error === null) return {};

  if (error instanceof APIError) return parseFormError(error.details);

  // plain string
  if (typeof error === "string") {
    return {
      form: error.substring(0, 100),
    };
  }

  // Zod error
  if (error instanceof ZodError) {
    const errors: {
      fields: Record<string, string>;
      form?: string;
    } = {
      fields: {},
    };

    for (const item of error._zod.def) {
      const keys = item.path;

      if (keys?.[0] === "body") keys.shift();

      const key = keys.join(".");
      errors.fields[key] = item.message;
    }
    return errors;
  }

  // Native JS
  if (error instanceof Error) {
    return {
      form: error.message,
    };
  }

  // Fetch API - FastAPI Error
  const message = messageErrorSchema.safeParse(error);
  if (message.success) {
    return { form: withType(String(message.data.detail), message.data.type) };
  }

  const validation = validationErrorSchema.safeParse(error);
  if (validation.success) {
    const errors: {
      fields: Record<string, string>;
      form?: string;
    } = {
      fields: {},
    };

    for (const item of validation.data.detail) {
      const keys = [...item.loc];

      // If the first location segment is "path", it means the error is about a URL path parameter
      // (not a body field). In this case we treat it as a root-level error.
      if (keys?.[0] === "path") {
        errors.form = withType(item.msg, item.type);
        continue;
      }

      if (keys?.[0] === "body") keys.shift();

      const key = keys.join(".");
      errors.fields[key] = item.msg;
    }
    return errors;
  }

  return {
    form: "Internal server error",
  };
}
