const PRIVACY_GROUP = '加密隧道';
const BOOTSTRAP_DOH = ['https://223.5.5.5/dns-query', 'https://223.6.6.6/dns-query'];
const TUNNEL_DOH = ['https://1.1.1.1/dns-query', 'https://8.8.8.8/dns-query'];
const ALWAYS_TLS = ['trojan', 'hysteria2', 'tuic', 'anytls'];

function hasEncryptedFirstHop(proxy) {
  if (!proxy || !proxy.name || proxy.name === PRIVACY_GROUP || proxy['dialer-proxy']) {
    return false;
  }
  if (proxy['skip-cert-verify'] !== undefined && proxy['skip-cert-verify'] !== false) {
    return false;
  }
  return ALWAYS_TLS.includes(proxy.type)
    || (['vless', 'vmess'].includes(proxy.type) && proxy.tls === true);
}

function main(config) {
  const proxies = (config.proxies || []).filter(hasEncryptedFirstHop);
  const proxyNames = proxies.map((proxy) => proxy.name);

  config.mode = 'rule';
  config.ipv6 = true;
  config['allow-lan'] = false;
  config['log-level'] = 'warning';
  config['geo-auto-update'] = false;
  config.proxies = proxies;
  config['proxy-groups'] = [{
    name: PRIVACY_GROUP,
    type: 'select',
    // An empty Mihomo group can resolve to COMPATIBLE (DIRECT).
    proxies: proxyNames.length ? proxyNames : ['REJECT'],
  }];

  // Remove inherited downloads and entry points that can carry separate routing policies.
  delete config['proxy-providers'];
  delete config['rule-providers'];
  delete config['sub-rules'];
  delete config.listeners;
  delete config.tunnels;
  delete config.ntp;

  config.rules = [
    'DOMAIN-SUFFIX,mediav.com,REJECT',
    'DST-PORT,53,REJECT',
    `MATCH,${PRIVACY_GROUP}`,
    'MATCH,REJECT',
  ];
  config.tun = {
    enable: true,
    stack: 'mixed',
    'auto-route': true,
    'auto-detect-interface': true,
    'strict-route': true,
    'dns-mode': 'hijack',
    'dns-hijack': ['any:53', 'tcp://any:53'],
  };
  config.dns = {
    enable: true,
    ipv6: true,
    'enhanced-mode': 'fake-ip',
    'respect-rules': false,
    'default-nameserver': BOOTSTRAP_DOH,
    // Only proxy endpoints use direct DNS, so connecting does not depend on the tunnel.
    'proxy-server-nameserver': BOOTSTRAP_DOH.map((url) => `${url}#DIRECT`),
    nameserver: TUNNEL_DOH.map((url) => `${url}#${PRIVACY_GROUP}`),
  };
  return config;
}
