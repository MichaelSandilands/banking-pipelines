# ISO 20022 message schemas

The official XML schemas (XSD) of two ISO 20022 messages, downloaded in a browser from
[iso20022.org](https://www.iso20022.org/iso-20022-message-definitions) on 15 December 2026 and
kept unchanged. The site's [terms of use](https://www.iso20022.org/terms-use) let anyone use and
reproduce this material under the ISO 20022 Intellectual Property Right Policy.

| File | Message | Downloaded from | SHA-256 |
| :--- | :--- | :--- | :--- |
| `camt.053.001.08.xsd` | Bank-to-customer statement, version 08 (generated 14 February 2019) | https://www.iso20022.org/message/12736/download | `338e9cb0c9989b5181802a7b773eece070d6815fc9d6483ac0579117bc24ccba` |
| `camt.053.001.14.xsd` | Bank-to-customer statement, version 14 (generated 2 March 2026); downloaded as `camt.053.001.14_0.xsd` | https://www.iso20022.org/message/23480/download | `4115741fcd10b4fc804349f960ac3f14bd88870ef7af51105488a319295cedf4` |
| `pain.001.001.09.xsd` | Customer credit transfer initiation, version 09 (generated 14 February 2019) | https://www.iso20022.org/message/14346/download | `de038b373e47b0077b1832ddd81f4b2f1eb25d35721f62da1e38b7f5a09fda24` |
| `pain.001.001.13.xsd` | Customer credit transfer initiation, version 13 (generated 2 March 2026) | https://www.iso20022.org/message/23503/download | `f6ab7c1763c0cf4e6f0fc61eb99e988fe1c243cc56a683ded9d25f71f6b305d9` |

The 2019 versions are the ones the pipeline reads and writes. The newest versions are here to
compare. `.gitattributes` keeps the files' bytes, including their Windows line endings, exactly
as downloaded.
