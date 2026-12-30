#!/usr/bin/env python3
"""
邮件公用库（跨项目统一入口）
=====================================================================
定位：所有项目发信 / 收信 **一律走本文件**，不要各项目自己写 SMTP/IMAP。

底层实现：helper_email.MailClient（唯一一份 SMTP/IMAP 实现，6+ 项目已在引用）
本文件负责：固定发件人、附件规范化、正文转 HTML、异常语义、命令行入口。

固定收发账号（默认）：张威 <zhangwei@j1.sale>
    - 发信：从该账号发出
    - 收信：运营回复也进这个邮箱，用 read_unread() 读未读
    - 账号口令来自 caidao_config/email.yml（600 权限，不进仓库、不打印）

跨项目引入方式：
    import sys
    sys.path.append('/home/yka-003/workspace/caidao')
    from helper_mail import send_mail, read_unread

    send_mail(
        to='a18190@qq.com',
        subject='【待确认】xxx',
        body='正文（纯文本）',
        attachments=[('/data/a.csv', '509-2-结果表-2812行.csv')],
    )

命令行：
    python3 helper_mail.py send --to a@b.com --subject "标题" \
        --body-file body.txt --attach "/path/file.csv::显示名.csv"
    python3 helper_mail.py unread --limit 10
    python3 helper_mail.py read 42
    python3 helper_mail.py whoami

指南文档：/home/yka-003/workspace/caidao/邮件发送公用库使用指南.md
"""

import argparse
import html as html_lib
import json
import os
import re
import sys
from pathlib import Path

CAIDAO_DIR = Path(__file__).resolve().parent
if str(CAIDAO_DIR) not in sys.path:
    sys.path.insert(0, str(CAIDAO_DIR))

import yaml  # noqa: E402

try:
    from helper_email import (  # noqa: E402
        EMAIL_SERVER,
        MAX_ATTACHMENT_BYTES,
        MailClient,
        MailError,
    )
except FileNotFoundError as exc:  # 账号配置缺失
    raise SystemExit(
        "找不到邮件账号配置：%s（期望路径 %s）" % (exc, CAIDAO_DIR / 'caidao_config' / 'email.yml')
    )

__all__ = [
    'MailError',
    'send_mail',
    'read_unread',
    'read_email',
    'get_client',
    'text_to_html',
    'resolve_sender',
    'DEFAULT_SENDER',
    'DEFAULT_SENDER_KEY',
]

# ---------------------------------------------------------------- 固定发件人

#: 本公用库的默认发件人（config 里的账号键）
DEFAULT_SENDER_KEY = 'user_1'
#: 本公用库的默认发件人地址（张威）——收发同账号
DEFAULT_SENDER = 'zhangwei@j1.sale'

#: 账号配置文件路径（可用环境变量 CAIDAO_EMAIL_CONFIG 覆盖）
CONFIG_PATH = Path(os.environ.get('CAIDAO_EMAIL_CONFIG') or (CAIDAO_DIR / 'caidao_config' / 'email.yml'))


def load_accounts(config_path=None):
    """读取账号配置（只返回键名，不打印口令）"""
    path = Path(config_path or CONFIG_PATH)
    if not path.exists():
        raise MailError("账号配置不存在: %s" % path)
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        # 口令明文文件，权限过宽会被同机其它用户读取
        print("[警告] 账号配置权限过宽（当前 %o），建议 chmod 600 %s" % (mode, path))
    with open(path, 'r', encoding='utf-8') as f:
        cfg = yaml.safe_load(f.read()) or {}
    accounts = {}
    for key, value in cfg.items():
        if isinstance(value, dict) and value.get('username') and value.get('password'):
            accounts[key] = value
    if not accounts:
        raise MailError("账号配置为空: %s" % path)
    return accounts


def resolve_sender(sender=None):
    """
    解析发件人 -> (账号键, 账号配置)
    :param sender: None(默认张威) / 配置键(如 'user_1') / 完整邮箱地址
    """
    accounts = load_accounts()
    key = sender or os.environ.get('MAIL_SENDER') or DEFAULT_SENDER_KEY
    if key in accounts:
        return key, accounts[key]
    if '@' in str(key):
        for name, acct in accounts.items():
            if acct['username'] == key:
                return name, acct
        raise MailError("账号配置里没有 %s（可用账号: %s）" % (key, ', '.join(sorted(accounts))))
    raise MailError("未知发件人 %r（可用账号: %s）" % (key, ', '.join(sorted(accounts))))


def get_client(sender=None):
    """构造 MailClient（发件人默认张威 zhangwei@j1.sale）"""
    _key, acct = resolve_sender(sender)
    return MailClient(acct['username'], acct['password'], server=EMAIL_SERVER, smtp_port=587)


# ---------------------------------------------------------------- 正文处理

def text_to_html(text):
    """把纯文本正文转成 HTML（段落 / 缩进块 / **强调**）"""
    out = []
    for para in text.split('\n\n'):
        lines = para.split('\n')
        if all((line.startswith('  ') or not line.strip()) for line in lines):
            block = '\n'.join(line[2:] if line.startswith('  ') else line for line in lines)
            out.append(
                '<pre style="font-family:Menlo,Consolas,monospace;font-size:12px;line-height:1.45;'
                'background:#f6f7f9;padding:8px;border-left:3px solid #ccc;white-space:pre-wrap">'
                + html_lib.escape(block) + '</pre>'
            )
            continue
        esc = html_lib.escape(para)
        esc = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', esc, flags=re.DOTALL)
        out.append('<p style="margin:0 0 10px;line-height:1.6">' + esc.replace('\n', '<br>') + '</p>')
    return ('<html><body style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
            'font-size:14px;color:#222">' + '\n'.join(out) + '</body></html>')


# ---------------------------------------------------------------- 发信

def send_mail(to, subject, body=None, html_body=None, attachments=None,
              sender=None, cc=None, bcc=None, dry_run=False,
              max_total_bytes=MAX_ATTACHMENT_BYTES, skip_missing=False):
    """
    发送邮件（支持附件）—— 公用库主入口
    :param to: 收件人（字符串或列表）
    :param subject: 主题
    :param body: 纯文本正文；只给 body 时自动生成 HTML 版
    :param html_body: HTML 正文（可选）
    :param attachments: [(路径, 显示名), ...] 或 [路径, ...]
    :param sender: 发件人（默认张威 zhangwei@j1.sale）
    :param cc/bcc: 抄送/密送
    :param dry_run: True 时只校验并返回摘要，不真发
    :return: {'sent', 'from', 'to', 'subject', 'attachments', 'total_bytes'}
    :raises MailError: 参数非法或发送失败
    """
    if body is None and html_body is None:
        raise MailError("正文为空：至少给 body 或 html_body")
    if html_body is None and body is not None:
        html_body = text_to_html(body)

    client = get_client(sender)
    if dry_run:
        _msg, stats, _envelope = client.build_message(
            to_addr=to, subject=subject, body=body, html_body=html_body,
            attachments=attachments, cc=cc, bcc=bcc,
            max_total_bytes=max_total_bytes, skip_missing=skip_missing)
        return {
            'sent': False,
            'dry_run': True,
            'from': client.username,
            'to': to if isinstance(to, str) else list(to),
            'cc': cc or [],
            'bcc': bcc or [],
            'subject': subject,
            'attachments': stats,
            'total_bytes': sum(s['bytes'] for s in stats),
        }

    result = client.send_with_attachments(
        to_addr=to, subject=subject, body=body, html_body=html_body,
        attachments=attachments, cc=cc, bcc=bcc,
        max_total_bytes=max_total_bytes, skip_missing=skip_missing)
    result['sent'] = True
    result['dry_run'] = False
    return result


# ---------------------------------------------------------------- 收信

def read_unread(limit=10, folder='inbox', mark_read=False, sender=None, with_body=True):
    """
    读取未读邮件（收发同账号：张威 zhangwei@j1.sale）
    :param limit: 最多返回数量（最新 N 封）
    :param folder: 文件夹，默认 inbox
    :param mark_read: True 时读取后标记已读（默认不动已读状态）
    :param with_body: 是否解析正文
    :return: [{'id','subject','from','to','date','body','body_html','attachments'}, ...]
    """
    return get_client(sender).fetch_unread(
        folder=folder, limit=limit, mark_read=mark_read, with_body=with_body)


def read_email(email_id, folder='inbox', sender=None):
    """读取指定邮件的完整内容（注意：旧接口取信会把邮件标记为已读）"""
    return get_client(sender).get_email_content(email_id, folder=folder)


# ---------------------------------------------------------------- 命令行

def _parse_attachment(raw):
    """'路径::显示名' -> (路径, 显示名)；没有 :: 时用文件名"""
    if '::' in raw:
        path, name = raw.split('::', 1)
        return path.strip(), name.strip()
    return raw.strip(), None


def _cmd_send(args):
    body = args.body
    if args.body_file:
        body = Path(args.body_file).read_text(encoding='utf-8')
    html_body = None
    if args.html_file:
        html_body = Path(args.html_file).read_text(encoding='utf-8')
    attachments = [_parse_attachment(x) for x in (args.attach or [])]
    result = send_mail(
        to=args.to, subject=args.subject, body=body, html_body=html_body,
        attachments=attachments, cc=args.cc, bcc=args.bcc, dry_run=args.dry_run)
    print('发件人: %s' % result['from'])
    print('收件人: %s' % ', '.join(result['to'] if isinstance(result['to'], list) else [result['to']]))
    print('主题  : %s' % result['subject'])
    print('附件  : %d 个，合计 %.1f KB' % (len(result['attachments']), result['total_bytes'] / 1024.0))
    for item in result['attachments']:
        print('   - %-46s %8.1f KB' % (item['name'], item['bytes'] / 1024.0))
    print('[dry-run] 未发送' if result['dry_run'] else '✅ 已发送')
    return 0


def _cmd_unread(args):
    items = read_unread(limit=args.limit, folder=args.folder, mark_read=args.mark_read)
    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return 0
    print('未读邮件 %d 封（账号 %s）' % (len(items), get_client().username))
    for item in items:
        print('-' * 70)
        print('[%s] %s' % (item['id'], item['subject']))
        print('  发件人: %s' % item['from'])
        print('  时间  : %s' % item['date'])
        if item.get('attachments'):
            print('  附件  : %s' % ', '.join(item['attachments']))
        if item.get('body'):
            body = item['body'].strip()
            print('  正文  : %s' % (body[:500] + ('…' if len(body) > 500 else '')))
    return 0


def _cmd_read(args):
    item = read_email(args.email_id, folder=args.folder)
    print(json.dumps(item, ensure_ascii=False, indent=2))
    return 0


def _cmd_whoami(args):
    key, acct = resolve_sender(None)
    print('默认发件人键: %s' % key)
    print('默认发件人  : %s' % acct['username'])
    print('SMTP        : %s:587 (STARTTLS)' % EMAIL_SERVER)
    print('IMAP        : %s:993 (SSL)' % EMAIL_SERVER)
    print('账号配置    : %s' % CONFIG_PATH)
    print('口令        : ******（不打印）')
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog='helper_mail',
        description='邮件公用库：统一发信（带附件）/ 读未读邮件（默认账号 张威 zhangwei@j1.sale）')
    sub = parser.add_subparsers(dest='command', required=True)

    p_send = sub.add_parser('send', help='发送邮件（可带附件）')
    p_send.add_argument('--to', required=True, action='append', help='收件人（可多次指定）')
    p_send.add_argument('--subject', required=True, help='主题')
    p_send.add_argument('--body', help='正文（纯文本）')
    p_send.add_argument('--body-file', help='正文文件（utf-8）')
    p_send.add_argument('--html-file', help='HTML 正文文件（utf-8）')
    p_send.add_argument('--attach', action='append', help='附件，格式 路径::显示名（可多次指定）')
    p_send.add_argument('--cc', action='append', help='抄送（可多次指定）')
    p_send.add_argument('--bcc', action='append', help='密送（可多次指定）')
    p_send.add_argument('--dry-run', action='store_true', help='只校验并打印摘要，不发送')
    p_send.set_defaults(func=_cmd_send)

    p_unread = sub.add_parser('unread', help='读取未读邮件')
    p_unread.add_argument('--limit', type=int, default=10, help='最多返回数量（默认 10）')
    p_unread.add_argument('--folder', default='inbox', help='文件夹（默认 inbox）')
    p_unread.add_argument('--mark-read', action='store_true', help='读取后标记为已读')
    p_unread.add_argument('--json', action='store_true', help='以 JSON 输出')
    p_unread.set_defaults(func=_cmd_unread)

    p_read = sub.add_parser('read', help='读取指定邮件内容')
    p_read.add_argument('email_id', help='邮件 ID（unread 列表里的 id）')
    p_read.add_argument('--folder', default='inbox', help='文件夹（默认 inbox）')
    p_read.set_defaults(func=_cmd_read)

    p_who = sub.add_parser('whoami', help='查看默认收发账号（不打印口令）')
    p_who.set_defaults(func=_cmd_whoami)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except MailError as exc:
        print('❌ %s' % exc)
        return 2


if __name__ == '__main__':
    sys.exit(main())
