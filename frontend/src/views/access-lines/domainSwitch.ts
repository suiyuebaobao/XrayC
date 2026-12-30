// 域名切换只能整体迁移来源域名下的所有入口，不能悄悄漏掉不兼容的协议。
import { isCfSupportedHttpsPort } from '../access-entries/entryProtocolMatrix';
import type { AccessEntrySummary, AccessNodeSummary, NodeDomain } from '@/services/api';

export function distinctRemark(node: Pick<AccessNodeSummary, 'remark' | 'ipDirectAddress' | 'publicHost' | 'publicPort'>) {
  const host = node.publicHost?.trim();
  const note = node.remark?.trim();
  return !note || [host, host + ':' + (node.publicPort || 443), node.ipDirectAddress?.trim()].includes(note) ? '' : note;
}

type Entry = Pick<AccessEntrySummary, 'nodeDomainId' | 'protocol' | 'transport' | 'security' | 'listenPort'>;
export function domainRows(domains: NodeDomain[], entries: Entry[]) {
  const byDomain = domains.map(domain => ({
    ...domain, rows: entries.filter(e => e.nodeDomainId === domain.id),
  }));
  return byDomain.map(target => ({
    ...target,
    sources: byDomain.filter(source => target.id && source.id && source.id !== target.id && source.rows.length &&
      source.rows.every(e => {
        if (e.security.toLowerCase() !== 'tls') return false;
        const protocol = e.protocol.toLowerCase();
        if (target.kind === 'direct') return ['trojan', 'vless', 'hysteria'].includes(protocol);
        return ['vless', 'trojan'].includes(protocol) && isCfSupportedHttpsPort(e.listenPort) &&
          ['ws', 'grpc', 'xhttp'].includes(e.transport.toLowerCase());
      })),
  }));
}
