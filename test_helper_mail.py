#!/usr/bin/env python3
"""
邮件公用库离线自测
- 不连网络（不测 SMTP/IMAP 实发）
- 不碰真实口令（用临时假配置）
运行：python3 -m pytest test_helper_mail.py -q
"""
import sys
from pathlib import Path

import pytest

CAIDAO_DIR = Path(__file__).resolve().parent
if str(CAIDAO_DIR) not in sys.path:
    sys.path.insert(0, str(CAIDAO_DIR))

import helper_email
import helper_mail
from helper_email import MailClient, MailError


@pytest.fixture()
def fake_config(tmp_path, monkeypatch):
    """把公用库指向一个临时假账号配置（口令是假的）"""
    path = tmp_path / 'email.yml'
    path.write_text(
        'user_1:\n  username: zhangwei@j1.sale\n  password: dummy-not-a-real-password\n',
        encoding='utf-8')
    monkeypatch.setattr(helper_mail, 'CONFIG_PATH', path)
    return path


@pytest.fixture()
def client(fake_config):
    return MailClient('zhangwei@j1.sale', 'dummy-not-a-real-password',
                      server='mail.j1.sale', smtp_port=587)


def _attachment_parts(msg):
    return [p for p in msg.walk() if p.get_filename()]


# ---------------------------------------------------------------- 附件入参规整

def test_normalize_attachments_accepts_str_tuple_dict(tmp_path):
    f = tmp_path / 'a.csv'
    f.write_text('x', encoding='utf-8')
    items = MailClient._normalize_attachments([
        str(f),
        (f, '显示名.csv'),
        {'path': str(f), 'name': '另一个.csv'},
    ])
    assert [name for _p, name in items] == ['a.csv', '显示名.csv', '另一个.csv']
    assert all(isinstance(p, Path) for p, _n in items)


def test_normalize_attachments_strips_directory_from_display_name(tmp_path):
    f = tmp_path / 'a.csv'
    f.write_text('x', encoding='utf-8')
    items = MailClient._normalize_attachments([(f, '/etc/passwd/../显示名.csv')])
    assert items[0][1] == '显示名.csv'


def test_normalize_attachments_rejects_bad_input():
    with pytest.raises(MailError):
        MailClient._normalize_attachments([123])
    with pytest.raises(MailError):
        MailClient._normalize_attachments([()])


# ---------------------------------------------------------------- 消息构建

def test_build_message_structure_with_attachment(client, tmp_path):
    f = tmp_path / 'a.csv'
    f.write_text('列1,列2\n', encoding='utf-8')
    msg, stats, envelope = client.build_message(
        to_addr='a18190@qq.com',
        subject='测试主题',
        body='正文一行',
        html_body='<html><body><p>正文一行</p></body></html>',
        attachments=[(f, '509-2-结果表-2812行.csv')],
    )
    assert msg.get_content_type() == 'multipart/mixed'
    assert msg['To'] == 'a18190@qq.com'
    assert msg['From'] == 'zhangwei@j1.sale'
    assert envelope == ['a18190@qq.com']
    parts = _attachment_parts(msg)
    assert len(parts) == 1
    assert parts[0].get_filename() == '509-2-结果表-2812行.csv'
    assert stats[0]['bytes'] == f.stat().st_size
    # 同时存在 text/plain 与 text/html 两个正文部分
    types = {p.get_content_type() for p in msg.walk()}
    assert 'text/plain' in types and 'text/html' in types


def test_build_message_missing_attachment_raises(client, tmp_path):
    with pytest.raises(MailError):
        client.build_message(to_addr='a@b.com', subject='s', body='b',
                             attachments=[(tmp_path / 'nope.csv', 'nope.csv')])


def test_build_message_size_limit_raises(client, tmp_path):
    f = tmp_path / 'big.bin'
    f.write_bytes(b'0' * 4096)
    with pytest.raises(MailError):
        client.build_message(to_addr='a@b.com', subject='s', body='b',
                             attachments=[(f, 'big.bin')], max_total_bytes=1024)


def test_build_message_invalid_address_raises(client):
    with pytest.raises(MailError):
        client.build_message(to_addr='not-an-email', subject='s', body='b')


def test_build_message_bcc_not_in_headers_but_in_envelope(client, tmp_path):
    f = tmp_path / 'a.txt'
    f.write_text('x', encoding='utf-8')
    msg, _stats, envelope = client.build_message(
        to_addr='a@b.com', subject='s', body='b',
        attachments=[(f, 'a.txt')], bcc='secret@b.com')
    assert msg['Bcc'] is None
    assert 'secret@b.com' in envelope


def test_skip_missing_attachment(client, tmp_path):
    msg, stats, _envelope = client.build_message(
        to_addr='a@b.com', subject='s', body='b',
        attachments=[(tmp_path / 'nope.csv', 'nope.csv')], skip_missing=True)
    assert stats == []
    assert not _attachment_parts(msg)


# ---------------------------------------------------------------- 正文转换

def test_text_to_html_escapes_and_bolds():
    html = helper_mail.text_to_html('第一段 **重点**\n\n  缩进块 <tag>')
    assert '&lt;tag&gt;' in html
    assert '<strong>重点</strong>' in html
    assert '<pre' in html


# ---------------------------------------------------------------- 账号解析

def test_resolve_sender_default_is_zhangwei(fake_config):
    key, acct = helper_mail.resolve_sender(None)
    assert key == 'user_1'
    assert acct['username'] == 'zhangwei@j1.sale'


def test_resolve_sender_by_address(fake_config):
    key, acct = helper_mail.resolve_sender('zhangwei@j1.sale')
    assert key == 'user_1'
    assert acct['username'] == 'zhangwei@j1.sale'


def test_resolve_sender_unknown_raises(fake_config):
    with pytest.raises(MailError):
        helper_mail.resolve_sender('nobody@j1.sale')


def test_get_client_uses_fixed_sender(fake_config):
    assert helper_mail.get_client().username == 'zhangwei@j1.sale'


# ---------------------------------------------------------------- 高层入口

def test_send_mail_dry_run_does_not_send(fake_config, tmp_path):
    f = tmp_path / 'a.csv'
    f.write_text('x', encoding='utf-8')
    result = helper_mail.send_mail(
        to='a@b.com', subject='主题', body='正文',
        attachments=[(f, 'a.csv')], dry_run=True)
    assert result['sent'] is False
    assert result['dry_run'] is True
    assert result['from'] == 'zhangwei@j1.sale'
    assert len(result['attachments']) == 1


def test_send_mail_requires_body(fake_config):
    with pytest.raises(MailError):
        helper_mail.send_mail(to='a@b.com', subject='主题')


def test_send_mail_builds_html_from_plain_text(fake_config, monkeypatch):
    captured = {}

    def fake_send(self, **kwargs):
        captured.update(kwargs)
        return {'from': self.username, 'attachments': [], 'total_bytes': 0}

    monkeypatch.setattr(helper_mail.MailClient, 'send_with_attachments', fake_send)
    helper_mail.send_mail(to='a@b.com', subject='主题', body='纯文本正文')
    assert '<html>' in captured['html_body']
    assert captured['body'] == '纯文本正文'


# ---------------------------------------------------------------- 回归护栏

def test_fetch_unread_uses_peek_not_rfc822():
    """读未读必须用 BODY.PEEK[]，否则一读就把未读标成已读"""
    src = (CAIDAO_DIR / 'helper_email.py').read_text(encoding='utf-8')
    assert "'(BODY.PEEK[])'" in src


def test_helper_email_public_api_present():
    for name in ('send_with_attachments', 'fetch_unread', 'build_message', 'MailError'):
        assert hasattr(helper_email, name) or hasattr(helper_email.MailClient, name)


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
