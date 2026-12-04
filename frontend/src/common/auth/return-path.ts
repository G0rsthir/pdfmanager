import { z } from "zod";

const KEY = "returnPath";

const returnPathSchema = z.string().regex(/^\/(?![/\\])/);

export function rememberReturnPath(
  location: Pick<Location, "pathname" | "search" | "hash">,
) {
  sessionStorage.setItem(
    KEY,
    location.pathname + location.search + location.hash,
  );
}

export function takeReturnPath(): string | undefined {
  const stored = returnPathSchema.safeParse(sessionStorage.getItem(KEY));
  sessionStorage.removeItem(KEY);
  return stored.data;
}
