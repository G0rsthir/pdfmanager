import { ErrorScreen } from "@/components/ui/error";
import { useSearchParamMulti } from "@/hooks/url";
import { ssoErrorText } from "./sso-errors";

export function SsoErrorPage() {
  const [params] = useSearchParamMulti({ code: { type: "string" } });
  const { title, description } = ssoErrorText(params.code);

  return (
    <ErrorScreen
      errorCode="SSO login"
      title={title}
      description={description}
    />
  );
}
