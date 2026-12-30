import { createHash } from "node:crypto";

export function referenceOf(token: string): string {
  // This digest is not a credential. The backend verifies the signature and
  // compares the exact canonical signed payload before revoking it.
  return createHash("sha256").update(Buffer.from(token.split(".")[0], "base64url")).digest("hex");
}
