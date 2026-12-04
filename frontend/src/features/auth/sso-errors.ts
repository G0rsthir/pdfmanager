export interface SsoErrorText {
  title: string;
  description: string;
}

const SSO_ERRORS: Record<string, SsoErrorText> = {
  account_disabled: {
    title: "Your account is disabled",
    description: "Ask an administrator to enable it",
  },
  account_does_not_support_oidc_authentication: {
    title: "Your account does not use SSO",
    description: "Use Password",
  },
  account_not_in_authorized_group: {
    title: "You have no access",
    description: "None of your groups at the SSO provider gives you access",
  },
  invalid_provider_configuration: {
    title: "The SSO provider is not set up correctly",
    description:
      "Its settings are incomplete. Ask an administrator to check the provider",
  },
  provider_disabled: {
    title: "This SSO provider is disabled",
    description:
      "Log in with another provider, or ask an administrator to enable it",
  },
};

// Default error
const LOGIN_FAILED: SsoErrorText = {
  title: "The SSO login failed",
  description: "Try again. If the login fails again, ask an administrator",
};

export function ssoErrorText(code: string | undefined): SsoErrorText {
  if (code && Object.hasOwn(SSO_ERRORS, code)) return SSO_ERRORS[code];
  return LOGIN_FAILED;
}
