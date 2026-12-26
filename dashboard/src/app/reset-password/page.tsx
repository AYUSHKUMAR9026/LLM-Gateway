import { CustomerAuthForm } from "@/components/customer-auth-form";

export default function ResetPassword() {
  return <main className="login"><section className="panel stack">
    <p className="brand">LLM Gateway</p><h1>Choose a new password</h1>
    <CustomerAuthForm action="reset-password" />
  </section></main>;
}
