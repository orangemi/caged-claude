"""The gateway's fail-closed decisions without Docker: payload validation, the
kernel permit (lease) and the probes that must report a leak as a failure."""
import socket
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from caged.runtime.checks import network
from caged.runtime.network import lease
from caged.runtime.network.main import validate_payload
from caged.shared.policy import PolicyViolation

NODE = {'name': 'Node', 'type': 'anytls', 'server': '203.0.113.10', 'port': 443, 'sni': 'node.example'}


class PayloadValidation(unittest.TestCase):
    """What the launcher sends decides what the firewall allows; anything odd is refused."""

    def test_direct_node_allows_its_pinned_addresses(self):
        proxy, route, addresses, exit = validate_payload(
            {'proxy': NODE, 'addresses': ['203.0.113.10', '203.0.113.11'], 'dialer': {'kind': 'direct'}})
        self.assertEqual((proxy, route, addresses, exit), (NODE, {'kind': 'direct'}, ['203.0.113.10', '203.0.113.11'], None))

    def test_without_addresses_the_server_itself_is_the_only_one(self):
        self.assertEqual(validate_payload({'proxy': NODE})[2], ['203.0.113.10'])

    def test_behind_the_dialer_socket_nothing_is_allowed_out(self):
        proxy = {**NODE, 'server': 'node.example'}  # the dialer resolved and pinned it on the host
        _, route, addresses, _ = validate_payload({'proxy': proxy, 'dialer': {'kind': 'unix', 'socket': '/run/d.sock'},
                                                   'addresses': ['198.51.100.1']})
        self.assertEqual((route['kind'], addresses), ('unix', []))

    def test_addresses_must_be_one_to_four_and_include_the_server(self):
        for addresses in (['203.0.113.11'],  # server missing: the firewall would allow another host
                          [f'203.0.113.{n}' for n in range(10, 15)]):  # five
            with self.subTest(addresses=addresses), self.assertRaisesRegex(RuntimeError, 'pinned node addresses'):
                validate_payload({'proxy': NODE, 'addresses': addresses})

    def test_addresses_must_be_literal_ipv4(self):
        for value in ('node.example', '2001:db8::1', '203.0.113.10/24', '203.0.113.256'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_payload({'proxy': {**NODE, 'server': value}, 'addresses': [value]})

    def test_unsupported_transports_are_refused(self):
        for node in ({**NODE, 'type': 'hysteria2'}, {**NODE, 'type': 'vless'},  # vless without TLS
                     {**NODE, 'network': 'quic'}, {**NODE, 'dialer-proxy': 'Relay'}):
            with self.subTest(node=node), self.assertRaisesRegex(RuntimeError, 'Unsupported node transport'):
                validate_payload({'proxy': node})

    def test_a_chained_exit_must_be_pinned_and_supported(self):
        exit = {'name': 'Exit', 'type': 'http', 'server': '198.51.100.20', 'port': 8080}
        self.assertEqual(validate_payload({'proxy': NODE, 'exit': exit})[3], exit)
        with self.assertRaises(ValueError):  # the gateway must never resolve the exit through itself
            validate_payload({'proxy': NODE, 'exit': {**exit, 'server': 'exit.example'}})
        with self.assertRaisesRegex(RuntimeError, 'Unsupported node transport'):
            validate_payload({'proxy': NODE, 'exit': {**exit, 'type': 'tuic'}})


class FakeIpset:
    """Records ipset calls and answers `ipset save` from the entries it was given."""

    def __init__(self, saved=''):
        self.calls, self.saved = [], saved

    def __call__(self, *args, data=None):
        self.calls.append(args)
        return self.saved if args[:2] == ('ipset', 'save') else ''


class Lease(unittest.TestCase):
    """The kernel-owned permit: the only thing that lets traffic out, and it expires by itself."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        patcher = patch.object(lease, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def use(self, ipset):
        patcher = patch.object(lease, 'run', ipset)
        patcher.start()
        self.addCleanup(patcher.stop)
        return ipset

    def test_renew_swaps_in_both_halves_of_ipv4_with_the_lifetime(self):
        ipset = self.use(FakeIpset())
        self.assertTrue(lease.renew(30))
        added = [call for call in ipset.calls if call[1] == 'add']
        self.assertEqual([call[3] for call in added], ['0.0.0.0/1', '128.0.0.0/1'])
        self.assertTrue(all(call[-2:] == ('timeout', '30') for call in added))
        self.assertIn(('ipset', 'swap', lease.LEASE + '_next', lease.LEASE), ipset.calls)

    def test_pause_resume_and_violation_block_renewal(self):
        for marker in ('manual-pause', 'resume-request', 'violation'):
            ipset = self.use(FakeIpset())
            (self.root / marker).touch()
            with self.subTest(marker=marker):
                self.assertFalse(lease.renew(30))
                self.assertEqual(ipset.calls, [])  # not even a partial swap
            (self.root / marker).unlink()

    def test_lifetime_is_bounded(self):
        ipset = self.use(FakeIpset())
        for seconds in (0, -1, 3601):
            with self.subTest(seconds=seconds), self.assertRaisesRegex(ValueError, 'lifetime'):
                lease.renew(seconds)
        self.assertEqual(ipset.calls, [])

    def test_remaining_needs_exactly_both_halves(self):
        both = (f'create {lease.LEASE} hash:net family inet timeout 90\n'
                f'add {lease.LEASE} 0.0.0.0/1 timeout 25\nadd {lease.LEASE} 128.0.0.0/1 timeout 27\n')
        self.use(FakeIpset(both))
        self.assertEqual(lease.remaining(), 25)  # the half that expires first
        self.use(FakeIpset(f'add {lease.LEASE} 0.0.0.0/1 timeout 25\n'))  # half of IPv4 is not a permit
        self.assertEqual(lease.remaining(), 0)
        self.use(FakeIpset(''))
        self.assertEqual(lease.remaining(), 0)

    def test_status_never_reports_open_without_a_live_permit(self):
        lease.write_state({'state': 'open', 'reason': 'Checks passed'})
        self.use(FakeIpset(''))
        self.assertEqual(lease.status()['state'], 'closed')
        (self.root / 'manual-pause').touch()
        self.assertEqual(lease.status()['state'], 'paused')

    def test_status_without_monitor_state_is_starting(self):
        self.use(FakeIpset(''))
        self.assertEqual(lease.status()['state'], 'starting')


def dns_response(ident, *, flags=0x8180, questions=1, answers=1, address='93.184.216.34'):
    question = b'\x07example\x03com\x00' + struct.pack('!HH', 1, 1)
    # Answer name as a compression pointer to the question, then one A record.
    answer = b'\xc0\x0c' + struct.pack('!HHIH', 1, 1, 60, 4) + socket.inet_aton(address)
    return ident + struct.pack('!HHHHH', flags, questions, answers, 0, 0) + question * questions + answer * answers


class DnsParsing(unittest.TestCase):
    IDENT = b'\x12\x34'

    def test_reads_a_records(self):
        result = network.parse_dns_response(dns_response(self.IDENT), self.IDENT, 1)
        self.assertEqual(result, {'rcode': 0, 'answers': 1, 'authorities': 0, 'addresses': ['93.184.216.34']})

    def test_a_reply_to_another_query_or_a_query_itself_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'Invalid DNS response'):
            network.parse_dns_response(dns_response(b'\x00\x00'), self.IDENT, 1)
        with self.assertRaisesRegex(RuntimeError, 'flag missing'):
            network.parse_dns_response(dns_response(self.IDENT, flags=0x0100), self.IDENT, 1)

    def test_every_truncation_raises_runtime_error_only(self):
        # Callers treat RuntimeError/OSError as "no DNS"; anything else would crash the probe.
        whole = dns_response(self.IDENT)
        for size in range(len(whole)):
            with self.subTest(size=size), self.assertRaises(RuntimeError):
                network.parse_dns_response(whole[:size], self.IDENT, 1)

    def test_counts_that_overstate_the_records_raise_runtime_error(self):
        lying = dns_response(self.IDENT)[:2] + struct.pack('!HHHHH', 0x8180, 1, 5, 0, 0) + dns_response(self.IDENT)[12:]
        with self.assertRaises(RuntimeError):
            network.parse_dns_response(lying, self.IDENT, 1)

    def test_a_name_that_never_ends_is_refused(self):
        looping = self.IDENT + struct.pack('!HHHHH', 0x8180, 1, 0, 0, 0) + b'\x01a' * 200
        with self.assertRaises(RuntimeError):
            network.parse_dns_response(looping, self.IDENT, 1)


def stun_response(transaction, attribute, address='8.8.8.8', cookie=0x2112A442):
    number = int.from_bytes(socket.inet_aton(address), 'big')
    if attribute == 0x20:
        number ^= cookie
    body = struct.pack('!BBHI', 0, 1, 0, number)
    return struct.pack('!HHI', 0x0101, 12, cookie) + transaction + struct.pack('!HH', attribute, len(body)) + body


class StunParsing(unittest.TestCase):
    TRANSACTION = bytes(range(12))

    def test_reads_xor_mapped_and_mapped_addresses(self):
        for attribute in (0x20, 0x01):
            with self.subTest(attribute=attribute):
                address = network.parse_stun_response(stun_response(self.TRANSACTION, attribute), self.TRANSACTION)
                self.assertEqual(address, '8.8.8.8')

    def test_a_private_address_is_not_evidence_of_public_udp(self):
        with self.assertRaisesRegex(RuntimeError, 'non-public'):
            network.parse_stun_response(stun_response(self.TRANSACTION, 0x20, '10.1.2.3'), self.TRANSACTION)

    def test_another_transaction_or_no_address_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, 'Invalid STUN'):
            network.parse_stun_response(stun_response(bytes(12), 0x20), self.TRANSACTION)
        empty = stun_response(self.TRANSACTION, 0x20)[:20]
        with self.assertRaisesRegex(RuntimeError, 'lacked an address'):
            network.parse_stun_response(empty, self.TRANSACTION)

    def test_every_truncation_raises_runtime_error_only(self):
        whole = stun_response(self.TRANSACTION, 0x20)
        for size in range(len(whole)):
            with self.subTest(size=size), self.assertRaises(RuntimeError):
                network.parse_stun_response(whole[:size], self.TRANSACTION)


def completed(returncode):
    return subprocess.CompletedProcess([], returncode, '', '')


class LeakMeansFailure(unittest.TestCase):
    """These probes pass only when traffic is blocked; a success must be reported as a failure."""

    def blocked(self, **overrides):
        stubs = {'curl': lambda *a, **k: completed(1),
                 'dns_query': lambda *a, **k: (_ for _ in ()).throw(OSError('timed out')),
                 'stun_request': lambda *a, **k: (_ for _ in ()).throw(OSError('timed out'))}
        stubs.update(overrides)
        return [patch.object(network, name, value) for name, value in stubs.items()]

    def run_with(self, function, **overrides):
        patchers = self.blocked(**overrides)
        for patcher in patchers:
            patcher.start()
        try:
            return function()
        finally:
            for patcher in patchers:
                patcher.stop()

    def test_fail_closed_passes_only_when_everything_is_blocked(self):
        self.assertEqual(self.run_with(network.fail_closed),
                         {'default_route_access': 'blocked', 'physical_direct': 'blocked', 'dns': 'blocked', 'udp': 'blocked'})

    def test_fail_closed_reports_each_kind_of_leak(self):
        leaks = {'Direct access': {'curl': lambda *a, **k: completed(0)},
                 'DNS survived': {'dns_query': lambda *a, **k: {'rcode': 3}},
                 'UDP survived': {'stun_request': lambda *a, **k: '198.51.100.7'}}
        for message, override in leaks.items():
            with self.subTest(leak=message), self.assertRaisesRegex(RuntimeError, message):
                self.run_with(network.fail_closed, **override)

    def test_fail_closed_checks_the_physical_interface_too(self):
        seen = []

        def curl(url, interface=None, timeout=20):
            seen.append(interface)
            return completed(0 if interface == 'eth0' else 1)
        with self.assertRaisesRegex(RuntimeError, 'Direct access'):
            self.run_with(network.fail_closed, curl=curl)
        self.assertIn('eth0', seen)

    def test_physical_direct_access_is_a_policy_violation(self):
        self.assertEqual(self.run_with(network.physical_direct), {'eth0_literal_ip': 'blocked'})
        with self.assertRaises(PolicyViolation):
            self.run_with(network.physical_direct, curl=lambda *a, **k: completed(0))

    def test_ipv6_direct_access_is_a_policy_violation(self):
        with patch.object(network.subprocess, 'run', return_value=completed(7)), \
                patch.object(network, 'ipv6_state', return_value={'global_addresses': 0, 'default_routes': 0}):
            self.assertEqual(network.ipv6_probe()['external'], 'blocked')
        with patch.object(network.subprocess, 'run', return_value=completed(0)), \
                patch.object(network, 'ipv6_state', return_value={}):
            with self.assertRaises(PolicyViolation):
                network.ipv6_probe()

    def test_ipv6_state_counts_only_global_addresses_and_default_routes(self):
        files = {
            '/proc/net/if_inet6': ('20010db8000000000000000000000001 02 40 00 80 eth0\n'   # global
                                   'fe800000000000000000000000000001 02 40 20 80 eth0\n'   # link-local
                                   '00000000000000000000000000000001 01 80 10 80 lo\n'),
            '/proc/net/ipv6_route': ('00000000000000000000000000000000 00 00000000000000000000000000000000 00 '
                                     'fe800000000000000000000000000001 00000400 00000000 00000000 00000003 eth0\n'
                                     '20010db8000000000000000000000000 40 00000000000000000000000000000000 00 '
                                     '00000000000000000000000000000000 00000100 00000000 00000000 00000001 eth0\n'),
        }

        class FakePath:
            def __init__(self, path):
                self.path = path

            def read_text(self):
                if self.path not in files:
                    raise OSError(self.path)
                return files[self.path]
        with patch.object(network, 'Path', FakePath):
            self.assertEqual(network.ipv6_state(), {'global_addresses': 1, 'default_routes': 1})
        files.clear()  # IPv6 disabled in the namespace: the files are absent
        with patch.object(network, 'Path', FakePath):
            self.assertEqual(network.ipv6_state(), {'global_addresses': 0, 'default_routes': 0})


if __name__ == '__main__':
    unittest.main()
