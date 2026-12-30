// 本文件负责出口管理粘贴内容的自动识别。
// 解析器只做字段提取和置信度提示，不直接保存数据库。
// 支持 Clash/mihomo YAML、常见 URI、Xray outbound JSON 和半结构化文本。
// 不确定的字段会保留为空并返回警告，由管理员人工确认。
// 后续扩展新协议时，应先加解析测试再扩展这里的映射规则。

import { parseDocument } from 'yaml';
import type { ExitEndpointConfig, ThirdPartyExitEndpointOutboundType } from '@/services/api';

export type ParsedThirdPartyLine = {
  resourceName: string;
  regionCode: string;
  providerName: string;
  outboundType: ThirdPartyExitEndpointOutboundType;
  host: string;
  port: number;
  outboundConfig: ExitEndpointConfig;
  streamConfig: ExitEndpointConfig;
  probeConfig: ExitEndpointConfig;
  confidence: 'high' | 'medium' | 'low';
  warnings: string[];
};

export type ParseThirdPartyLinesResult = {
  lines: ParsedThirdPartyLine[];
  errors: string[];
};

type LooseRecord = Record<string, unknown>;

const uriPattern = /\b(vless|trojan|ss|hysteria2|hy2|socks5?|http|https):\/\/[^\s'"<>]+/gi;

const MAX_INPUT = 512 * 1024;

export function parseThirdPartyLines(raw: string): ParseThirdPartyLinesResult {
  if (raw.length > MAX_INPUT || new TextEncoder().encode(raw).length > MAX_INPUT) {
    return { lines: [], errors: ['粘贴内容不能超过 512 KiB，请分批导入。'] };
  }
  const text = raw.trim();
  if (!text) return { lines: [], errors: [] };
  const lines: ParsedThirdPartyLine[] = [], errors: string[] = [];
  const push = (line: ParsedThirdPartyLine | null, index: number) => {
    if (line) lines.push(line);
    else errors.push('第 ' + (index + 1) + ' 条未识别，请核对协议、主机和端口。');
  };
  try {
    if (/^(?:[{[]|[\w-]+\s*:($|\s)|-\s+[{a-z])/im.test(text)
        && !/^(?:vless|trojan|ss|hysteria2|hy2|socks5?|https?):\/\//i.test(text)) {
      let value: unknown;
      try {
        value = JSON.parse(text);
      } catch {
        // 禁止别名展开、隐式类型转换与解析器日志，避免上游凭据被写入开发者控制台。
        const inline = !text.includes('\n') && !text.startsWith('{') && /^name\s*:.*,\s*type\s*:/i.test(text);
        const doc = parseDocument(inline ? '{' + text + '}' : text, {
          schema: 'failsafe', logLevel: 'silent', prettyErrors: false, strict: true,
        });
        if (doc.errors.length || doc.warnings.length) throw new Error();
        value = doc.toJS({ maxAliasCount: 0 });
      }
      const root = record(value);
      const rows = Array.isArray(value) ? value : root.proxies ?? root.outbounds;
      if (Array.isArray(rows)) rows.forEach((row, i) => push(recordToLine(row), i));
      else {
        const candidate = recordToLine(value);
        if (candidate) lines.push(candidate);
        else if (!root.proxies && !root.outbounds) lines.push(...parsePlainTextInput(text));
      }
    } else {
      const uris = [...text.matchAll(uriPattern)];
      if (uris.length) uris.forEach(([uri], i) => push(uriToLine(uri), i));
      else lines.push(...parsePlainTextInput(text));
    }
  } catch {
    return { lines: [], errors: ['配置格式不正确或使用了不支持的 YAML 引用，请核对后再导入。'] };
  }
  if (!lines.length && !errors.length) errors.push('未识别到可导入的线路，请检查格式或手动填写。');
  return { lines, errors };
}

function decodeBase64(text: string) {
  const value = text.replace(/-/g, '+').replace(/_/g, '/');
  return new TextDecoder('utf-8', { fatal: true }).decode(Uint8Array.from(atob(value), (ch) => ch.charCodeAt(0)));
}

function uriToLine(uri: string): ParsedThirdPartyLine | null {
  try {
    if (/^ss:\/\//i.test(uri) && !uri.split('#')[0].includes('@')) {
      const [payload, fragment] = uri.slice(5).split('#');
      uri = 'ss://' + decodeBase64(payload) + (fragment ? '#' + fragment : '');
    }
    const url = new URL(uri);
    const protocol = normalizeType(url.protocol.replace(':', ''));
    if (!protocol) {
      return null;
    }
    const params = url.searchParams;
    const name = decodeURIComponent(url.hash.replace(/^#/, '')) || url.hostname;
    let username = decodeURIComponent(url.username || '');
    let password = decodeURIComponent(url.password || '');
    if (protocol === 'shadowsocks' && username && !password) {
      const userInfo = username.includes(':') ? username : decodeBase64(username);
      const colon = userInfo.indexOf(':');
      if (colon < 1) return null;
      username = userInfo.slice(0, colon);
      password = userInfo.slice(colon + 1);
    }
    const base: LooseRecord = {
      name,
      type: protocol,
      server: url.hostname.replace(/^\[|\]$/g, ''),
      port: url.port || (url.protocol === 'https:' ? '443' : url.protocol === 'http:' ? '80' : ''),
      uuid: protocol === 'vless' ? username : '',
      username: protocol === 'socks' || protocol === 'http' ? username : '',
      password: protocol === 'trojan' || protocol === 'hysteria' ? password || username : password,
      method: protocol === 'shadowsocks' ? username.split(':')[0] : '',
      network: params.get('type') || params.get('network') || params.get('net') || '',
      security: params.get('security') || '',
      servername: params.get('sni') || params.get('servername') || params.get('peer') || '',
      flow: params.get('flow') || '',
      path: params.get('path'), transport_host: params.get('host'), mode: params.get('mode'),
      'client-fingerprint': params.get('fp') || params.get('fingerprint') || '',
      'reality-opts': {
        'public-key': params.get('pbk') || params.get('public-key') || '',
        'short-id': params.get('sid') || params.get('short-id') || '',
      },
    };
    return recordToLine(base);
  } catch {
    return null;
  }
}

function parsePlainTextInput(text: string) {
  const protocol = normalizeType(firstMatch(text, /\b(vless|trojan|shadowsocks|ss|hy2|hysteria2|socks5?|http)\b/i));
  const host = firstMatch(text, /\b(?:server|host|address|addr)\s*[:=]\s*([A-Za-z0-9.-]+)/i)
    || firstMatch(text, /\b((?:\d{1,3}\.){3}\d{1,3}|[A-Za-z0-9][A-Za-z0-9.-]+\.[A-Za-z]{2,})\b/);
  const port = Number(firstMatch(text, /\bport\s*[:=]\s*(\d{1,5})\b/i) || firstMatch(text, /^\s*(\d{2,5})\s*$/m) || 0);
  if (!protocol || !host || !port) {
    return [];
  }
  const line = recordToLine({
    name: firstMatch(text, /\bname\s*[:=]\s*["']?([^"'\n]+)/i) || host,
    type: protocol,
    server: host,
    port,
    uuid: firstMatch(text, /\b(?:uuid|id)\s*[:=]\s*([0-9a-f-]{32,36})/i),
    password: firstMatch(text, /\b(?:password|pass|passwd|auth)\s*[:=]\s*([^\s]+)/i),
    username: firstMatch(text, /\b(?:username|user|account)\s*[:=]\s*([^\s]+)/i),
    network: firstMatch(text, /\b(?:network|net|transport)\s*[:=]\s*([^\s]+)/i),
    tls: firstMatch(text, /\btls\s*[:=]\s*([^\s]+)/i),
    servername: firstMatch(text, /\b(?:sni|servername|server_name)\s*[:=]\s*([^\s]+)/i),
    security: firstMatch(text, /\b(?:security|tls)\s*[:=]\s*([^\s]+)/i),
    flow: firstMatch(text, /\bflow\s*[:=]\s*([^\s]+)/i),
    'client-fingerprint': firstMatch(text, /\b(?:fp|fingerprint)\s*[:=]\s*([^\s]+)/i),
    'reality-opts': {
      'public-key': firstMatch(text, /\b(?:pbk|public-key|public_key)\s*[:=]\s*([^\s]+)/i),
      'short-id': firstMatch(text, /\b(?:sid|short-id|short_id)\s*[:=]\s*([^\s]*)/i),
    },
  });
  return line ? [line] : [];
}

function recordToLine(value: unknown): ParsedThirdPartyLine | null {
  const data = record(value);
  const outboundType = normalizeType(textValue(data.type ?? data.protocol ?? data.outbound_type));
  const host = textValue(data.server ?? data.host ?? data.address ?? data.addr);
  const port = Number(data.port || 0);
  if (!outboundType || !host || !Number.isInteger(port) || port < 1 || port > 65535 || /[\s/@?#]/.test(host)) {
    return null;
  }
  const name = textValue(data.name ?? data.remarks ?? data.ps) || `${host}:${port}`;
  const nestedReality = record(data['reality-opts'] ?? data.reality_opts ?? data.reality);
  const network = textValue(data.network ?? data.net ?? data.transport);
  const stream: ExitEndpointConfig = network ? { network } : {};
  if (network === 'xhttp') {
    const opts = record(data['xhttp-opts']);
    if (data.path || opts.path) stream.xhttp_path = textValue(data.path ?? opts.path);
    if (data.transport_host || opts.host) stream.xhttp_host = textValue(data.transport_host ?? opts.host);
    if (data.mode || opts.mode) stream.xhttp_mode = textValue(data.mode ?? opts.mode);
  }
  const serverName = textValue(data.servername ?? data.server_name ?? data.sni ?? data.peer);
  const publicKey = textValue(nestedReality['public-key'] ?? nestedReality.public_key ?? data.public_key ?? data.pbk);
  const shortId = textValue(nestedReality['short-id'] ?? nestedReality.short_id ?? data.short_id ?? data.sid);
  const security = normalizeSecurity(data, publicKey);
  const outboundConfig = configForType(outboundType, data, { serverName, publicKey, shortId, security });
  const warnings = warningsForLine(outboundType, outboundConfig);
  return {
    resourceName: name,
    regionCode: guessRegion(name),
    providerName: '',
    outboundType,
    host,
    port,
    outboundConfig,
    streamConfig: stream,
    probeConfig: {},
    confidence: warnings.length === 0 ? 'high' : 'medium',
    warnings,
  };
}

function configForType(
  outboundType: ThirdPartyExitEndpointOutboundType,
  data: LooseRecord,
  reality: { serverName: string; publicKey: string; shortId: string; security: string },
) {
  if (outboundType === 'vless') {
    return compact({
      uuid: textValue(data.uuid ?? data.id),
      security: reality.security,
      server_name: reality.serverName,
      flow: textValue(data.flow),
      fingerprint: textValue(data['client-fingerprint'] ?? data.fingerprint ?? data.fp),
      public_key: reality.publicKey,
      short_id: reality.shortId,
    });
  }
  if (outboundType === 'trojan' || outboundType === 'hysteria') {
    return compact({ password: credentialValue(data.password ?? data.pass ?? data.auth), server_name: reality.serverName });
  }
  if (outboundType === 'shadowsocks') {
    return compact({ method: textValue(data.cipher ?? data.method), password: credentialValue(data.password ?? data.pass) });
  }
  return compact({
    username: textValue(data.username ?? data.user ?? data.account),
    password: credentialValue(data.password ?? data.pass ?? data.auth),
  });
}

function warningsForLine(outboundType: ThirdPartyExitEndpointOutboundType, config: ExitEndpointConfig) {
  const warnings: string[] = [];
  if (outboundType === 'vless' && !textValue(config.uuid)) {
    warnings.push('VLESS 缺少 UUID');
  }
  if (outboundType === 'vless' && textValue(config.security) === 'reality' && !textValue(config.public_key)) {
    warnings.push('Reality 缺少 public_key');
  }
  if ((outboundType === 'trojan' || outboundType === 'hysteria' || outboundType === 'shadowsocks') && !textValue(config.password)) {
    warnings.push('缺少密码或认证字段');
  }
  return warnings;
}

function normalizeType(value: unknown): ThirdPartyExitEndpointOutboundType | '' {
  const normalized = textValue(value).toLowerCase();
  if (normalized === 'socks' || normalized === 'socks5') {
    return 'socks';
  }
  if (normalized === 'http' || normalized === 'https') {
    return 'http';
  }
  if (normalized === 'ss' || normalized === 'shadowsocks') {
    return 'shadowsocks';
  }
  if (normalized === 'hy2' || normalized === 'hysteria2' || normalized === 'hysteria') {
    return 'hysteria';
  }
  if (normalized === 'vless' || normalized === 'trojan') {
    return normalized;
  }
  return '';
}

function normalizeSecurity(data: LooseRecord, publicKey: string) {
  const security = textValue(data.security).toLowerCase();
  if (security === 'none' || security === 'reality' || security === 'tls') {
    return security;
  }
  if (publicKey) {
    return 'reality';
  }
  return data.tls === true || textValue(data.tls) === 'true' ? 'tls' : '';
}

// 保留密码中的逗号、分号和有效空格，避免按半结构化文本误清理已解码字段。
function credentialValue(value: unknown) {
  return typeof value === 'string' ? value : '';
}

function compact(value: LooseRecord) {
  return Object.fromEntries(Object.entries(value).filter(([, item]) => item !== undefined && item !== null)) as ExitEndpointConfig;
}

function record(value: unknown): LooseRecord {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as LooseRecord : {};
}

function textValue(value: unknown) {
  return typeof value === 'string'
    ? cleanImportedScalar(value)
    : value === undefined || value === null
      ? ''
      : cleanImportedScalar(String(value));
}

function firstMatch(text: string, pattern: RegExp) {
  return cleanImportedScalar(text.match(pattern)?.[1] ?? '');
}

function cleanImportedScalar(value: string) {
  return value
    .trim()
    .replace(/^['"`]|['"`]$/g, '')
    .replace(/[;,]+$/g, '')
    .trim();
}

function guessRegion(name: string) {
  const value = name.toLowerCase();
  if (/(hk|香港|hong\s*kong)/i.test(value)) return 'HK';
  if (/(us|美国|united\s*states|america)/i.test(value)) return 'US';
  if (/(sg|新加坡|singapore)/i.test(value)) return 'SG';
  if (/(jp|日本|japan)/i.test(value)) return 'JP';
  if (/(tw|台湾|taiwan)/i.test(value)) return 'TW';
  return '';
}
