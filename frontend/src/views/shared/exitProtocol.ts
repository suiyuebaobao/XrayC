// 协议字段与已有配置双向转换；只修改当前字段，保留其余高级选项与本机自动生成的密钥。
import type { ExitEndpointConfig, ThirdPartyExitEndpointOutboundType as Protocol } from '@/services/api';
import { parseJsonObject, setVlessOutboundSecurity, type VlessSecurityMode } from '../exit-pools/exitPoolsPageHelpers';
import { formatJson } from '../line-pool/format';

export type ProtocolField = { key: string; label: string; required?: boolean; choices?: string[] };
const aliases: Record<string, string[]> = {
  uuid: ['id'], server_name: ['servername', 'sni'], password: ['pass', 'auth'],
  username: ['user'], method: ['cipher'], public_key: ['publicKey', 'reality_public_key'],
  short_id: ['shortId', 'reality_short_id', 'realityShortId'],
};

export function configObject(text: string, section: string): ExitEndpointConfig {
  try { return parseJsonObject(text); }
  catch { throw new Error(section + '必须是有效的 JSON 对象，请展开高级配置检查。'); }
}

export function readField(data: ExitEndpointConfig, key: string) {
  const field = [key, ...(aliases[key] ?? [])].find((k) => typeof data[k] === 'string' && String(data[k]).length);
  return field ? String(data[field]) : '';
}

export function updateField(text: string, key: string, value: string) {
  const data = configObject(text, '连接配置');
  for (const alias of aliases[key] ?? []) delete data[alias];
  data[key] = value;
  return formatJson(data);
}

export function changeSecurity(text: string, security: VlessSecurityMode) {
  // JSON 无效时不能用默认配置覆盖尚未完成的手工编辑。
  configObject(text, '连接配置');
  return setVlessOutboundSecurity(text, security);
}

export function protocolFields(protocol: Protocol, security: VlessSecurityMode, local = false): ProtocolField[] {
  const serverName = { key: 'server_name', label: 'Server Name（SNI）' };
  const password = { key: 'password', label: '密码', required: true };
  if (protocol === 'vless') {
    const fields: ProtocolField[] = [{ key: 'uuid', label: 'UUID', required: true }];
    if (security !== 'none') fields.push({ ...serverName, required: security === 'reality' });
    if (security === 'reality' && !local) fields.push(
      { key: 'public_key', label: 'REALITY 公钥', required: true }, { key: 'short_id', label: 'Short ID' },
    );
    if (security !== 'none') fields.push(
      { key: 'flow', label: 'Flow 流控', choices: ['xtls-rprx-vision'] },
      { key: 'fingerprint', label: '客户端指纹', choices: ['chrome', 'firefox', 'safari', 'edge', 'random'] },
    );
    return fields;
  }
  if (protocol === 'trojan' || protocol === 'hysteria') return [password, { ...serverName, required: protocol === 'trojan' }];
  if (protocol === 'shadowsocks') return [{ key: 'method', label: '加密方式', required: true }, password];
  return [{ key: 'username', label: '账号' }, { key: 'password', label: '密码' }];
}

export function fieldIssue(field: ProtocolField, data: ExitEndpointConfig, protocol: Protocol) {
  const value = readField(data, field.key).trim();
  if (!value && field.required) return '请填写' + field.label;
  if (!value && (protocol === 'socks' || protocol === 'http') &&
      Boolean(readField(data, 'username')) !== Boolean(readField(data, 'password'))) return '账号和密码需同时填写或同时留空';
  if (!value) return '';
  if (field.key === 'uuid' && !/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i.test(value)) return '请核对 UUID 格式';
  if (field.key === 'short_id' && !/^(?:[a-f0-9]{2}){1,8}$/i.test(value)) return 'Short ID 应为最多 16 位的偶数长度十六进制';
  if (field.key === 'server_name' && /[\s/@?#:]/.test(value)) return '请填写主机名，不要包含端口或路径';
  if (field.key === 'public_key' && !/^[A-Za-z0-9_-]{43}=?$/.test(value)) return '请核对 REALITY 公钥格式';
  return '';
}
