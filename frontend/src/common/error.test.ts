import { describe, expect, it } from "vitest";

import { parseAPIError, parseFormError, toAPIError } from "./error";

const ruleWithoutField = {
  detail: "You cannot delete your own account",
  type: "self_account_deletion_forbidden",
};
const ruleOnField = {
  detail: [
    {
      type: "invalid_old_password",
      loc: ["body", "password_old"],
      msg: "Old password is wrong",
    },
  ],
};

describe("parseAPIError", () => {
  it("shows a rule without a field with its type, and keeps the type", () => {
    const error = parseAPIError(ruleWithoutField);

    expect(error.message).toBe(
      "You cannot delete your own account (self_account_deletion_forbidden)",
    );
    expect(error.type).toBe("self_account_deletion_forbidden");
  });

  it("shows the first error on a field with its field and its type", () => {
    const error = parseAPIError(ruleOnField);

    expect(error.message).toBe(
      "password_old: Old password is wrong (invalid_old_password)",
    );
    expect(error.type).toBe("invalid_old_password");
  });

  it("shows only the message of an error without a type", () => {
    const error = parseAPIError({ detail: "Invalid username or password" });

    expect(error.message).toBe("Invalid username or password");
    expect(error.type).toBeUndefined();
  });
});

describe("toAPIError", () => {
  it("keeps the status of the response, with the message and the type", () => {
    const error = toAPIError(
      ruleWithoutField,
      new Response(null, { status: 403 }),
    );

    expect(error.status).toBe(403);
    expect(error.type).toBe("self_account_deletion_forbidden");
    expect(parseAPIError(error)).toBe(error);
  });

  it.each([400, 401, 403, 404, 422])("does not try a %i again", (status) => {
    const error = toAPIError(ruleWithoutField, new Response(null, { status }));

    expect(error.isTemporary).toBe(false);
  });

  it.each([500, 502, 504])("tries a %i again", (status) => {
    const error = toAPIError("Bad Gateway", new Response(null, { status }));

    expect(error.isTemporary).toBe(true);
  });

  it("tries again when no response came", () => {
    const error = toAPIError(new TypeError("Failed to fetch"), undefined);

    expect(error.status).toBeUndefined();
    expect(error.isTemporary).toBe(true);
  });

  it("keeps the errors of the fields for a form", () => {
    const error = toAPIError(ruleOnField, new Response(null, { status: 422 }));

    expect(parseFormError(error)).toEqual({
      fields: { password_old: "Old password is wrong" },
    });
  });
});

describe("parseFormError", () => {
  it("shows a rule without a field on the form, with its type", () => {
    expect(parseFormError(ruleWithoutField)).toEqual({
      form: "You cannot delete your own account (self_account_deletion_forbidden)",
    });
  });

  it("shows a rule on a field with only its message", () => {
    expect(parseFormError(ruleOnField)).toEqual({
      fields: { password_old: "Old password is wrong" },
    });
  });

  it("shows an error of a path parameter on the form, with its type", () => {
    const error = {
      detail: [
        {
          type: "uuid_parsing",
          loc: ["path", "id"],
          msg: "Input should be a valid UUID",
        },
      ],
    };

    expect(parseFormError(error)).toEqual({
      fields: {},
      form: "Input should be a valid UUID (uuid_parsing)",
    });
  });
});
