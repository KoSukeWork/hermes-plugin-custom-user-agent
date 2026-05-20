# custom-user-agent installed

Add a config block like this to `$HERMES_HOME/config.yaml`, then restart Hermes / the gateway:

```yaml
plugins:
  enabled:
    - custom-user-agent
  disabled: []

  custom_user_agent:
    enabled: true
    api_modes: [codex_responses]
    base_urls:
      - http://your-openai-compatible-endpoint/v1
    user_agent: "codex_cli_rs/0.132.0 (Ubuntu 24.04; x86_64) WindowsTerminal"
    headers:
      originator: codex_cli_rs
```

The plugin does not inject a default browser User-Agent. Configure `user_agent` explicitly.
