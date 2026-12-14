import { z } from "zod";

export const loginSchema = z.object({
  username: z.string().trim().min(1, "Enter your username.").max(100),
  password: z.string().min(1, "Enter your password.").max(1024),
});
export const passwordSchema = z.object({
  current_password: z.string().min(1, "Enter your current password.").max(1024),
  new_password: z.string().min(12, "Use at least 12 characters.").max(1024),
});
export const reasonSchema = z.string().trim().min(1, "Enter a reason.").max(500).regex(/^[ -~]+$/, "Use printable ASCII characters in the audit reason.");
