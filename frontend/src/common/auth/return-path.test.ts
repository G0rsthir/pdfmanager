import { beforeEach, describe, expect, it } from "vitest";

import { rememberReturnPath, takeReturnPath } from "./return-path";

beforeEach(() => {
  sessionStorage.clear();
});

describe("takeReturnPath", () => {
  it("gives the page with its query string and its hash", () => {
    rememberReturnPath({
      pathname: "/search",
      search: "?status=unread&label=test",
      hash: "#results",
    });

    expect(takeReturnPath()).toBe("/search?status=unread&label=test#results");
  });

  it("gives the page once", () => {
    rememberReturnPath({ pathname: "/admin/users", search: "", hash: "" });

    expect(takeReturnPath()).toBe("/admin/users");
    expect(takeReturnPath()).toBeUndefined();
  });

  it("gives nothing when no page was kept", () => {
    expect(takeReturnPath()).toBeUndefined();
  });

  it.each(["//evil.example", "/\\evil.example", "https://evil.example", ""])(
    "refuses %j, which is not a path of App",
    (value) => {
      sessionStorage.setItem("returnPath", value);

      expect(takeReturnPath()).toBeUndefined();
    },
  );
});
