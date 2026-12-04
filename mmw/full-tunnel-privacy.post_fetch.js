// Append this file to overrides/full-tunnel-privacy.js when installing in MMW.
// MMW also runs enabled scripts on subscriptions without an explicit selection.
const applyFullTunnelPrivacy = main;

main = function (config) {
  const rules = config.rules || [];
  if (rules.length !== 2 || rules[0] !== 'DOMAIN,mmw-full-tunnel.invalid,REJECT'
      || rules[1] !== 'MATCH,REJECT') {
    return config;
  }
  return applyFullTunnelPrivacy(config);
};
