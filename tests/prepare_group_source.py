"""Extend only wx-dev upstream in a disposable source tree. Never install this test binary."""

import argparse
from pathlib import Path

# wx-dev 4.14.0 Control::Inbound always emits type 1 and an empty msgsource.
# Synthetic test markers below never enter the plugin or the unmodified Hub.
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("scratch", type=Path, help="disposable Agent WeChat 4.14.0 checkout")
args = parser.parse_args()
path = args.scratch / "packages/native-client-rust/crates/wechat-simulator/src/engine.rs"
src = path.read_text()
start = src.index("Control::Inbound {")
end = src.index("Control::SavedLoginFault", start)
block = src[start:end]
marker = 'let body = format!("{envelope}{body}");'
if block.count(marker) != 1 or block.count('"<msgsource/>"') != 1:
    raise SystemExit("unsupported or already configured simulator fixture")
block = block.replace(
    marker,
    r"""let mut fixture_kind = 1;
                let mut fixture_source = String::from("<msgsource/>");
                let mut fixture_body = body.clone();
                if sender.is_some() && body.starts_with("mention:") {
                    fixture_source = format!("<msgsource><atuserlist>{}</atuserlist></msgsource>", own(&account));
                } else if sender.is_some() && body.starts_with("quote:") {
                    let (_, rest) = body.split_once(':').unwrap();
                    let (server, title) = rest.split_once(':').unwrap();
                    ensure!(server.bytes().all(|x| x.is_ascii_digit()), "invalid test ID");
                    fixture_kind = 49;
                    fixture_body = format!("<msg><appmsg><type>57</type><title>{title}</title><refermsg><type>1</type><svrid>{server}</svrid><fromusr>{peer}</fromusr><chatusr>{}</chatusr><content>synthetic-reply</content></refermsg></appmsg></msg>", own(&account));
                }
                let body = format!("{envelope}{fixture_body}");""",
)
block = block.replace("1,\n                    &from,", "fixture_kind,\n                    &from,")
block = block.replace('(body.as_bytes(), "<msgsource/>")', "(body.as_bytes(), &fixture_source)")
if "fixture_kind," not in block or "&fixture_source)" not in block:
    raise SystemExit("unknown upstream control shape")
path.write_text(src[:start] + block + src[end:])
