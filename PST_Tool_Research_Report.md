# Old Outlook PST archive: a self-hosted tool to search and classify it

*Research report for the office IT team, 9 December 2026*

> **How to read this report**
> - Licences, last release or commit dates, and archived status were checked on primary sources in December 2026.
> - A separate fact-checker re-checked the claims about PST readers, platforms and decryption. Their corrections are applied here.
> - Some claims were **not** re-checked by the fact-checker. They come from the researchers' reading of primary sources. Treat their version numbers and limits as "observed; please confirm before you use them". They are:
>   - Section 1: the search-engine and classification bullets.
>   - Sections 5 to 8: architecture, classification, user interface and security.
>   - Section 10: vendor details and Microsoft 365 limits.
> - A final reviewer then checked the whole report against the research and primary sources. Its corrections are applied too, including updated Microsoft 365 limits (December 2026).
> - Every effort, cost and hardware number is a rough estimate, and the text says so each time.
> - This is not legal advice.

---

## 1. Bottom line

- **Build your own pipeline from proven open-source parts. Do not fork one platform.** No open-source project does the whole job well today: upload, decrypt, classify, then email-style search. The three closest:
  - [ICIJ Datashare](https://github.com/ICIJ/datashare) and [Open Archiver](https://github.com/LogicLabs-OU/OpenArchiver) read PSTs with parsers from the java-libpst family. Those [refuse "high"-encrypted PSTs](https://raw.githubusercontent.com/epfromer/pst-extractor/master/src/PSTFile.class.ts).
  - [OpenAleph](https://github.com/openaleph/openaleph) uses readpst, which does read "high" mode. But it loses most Outlook detail, uses a heavy stack, and marks partly parsed files as "failed".
  - None of them classifies content.

  Use Datashare and Open Archiver in a short trial so your users can see what they like. Then build.
- **Read PST files with libpff.** Use the Python package [`libpff-python`](https://pypi.org/project/libpff-python/), version 20261030 or newer (LGPL-3.0).
  - It is the only actively maintained open-source engine that handles all of these:
    - ANSI and Unicode PSTs
    - Outlook 2013+ OSTs
    - both PST scrambling modes
  - The C library and its `pffexport -m recovered` tool also recover deleted items. The Python package exposes only orphan items, so run recovery as a separate `pffexport` step.
  - Cross-check it with **readpst**, and always run readpst with `-D`.
  - libpff calls itself "alpha". It fixed a [large-file bug](https://github.com/libyal/libpff/issues/170) in October 2026. Test it on your own files first.
- **Read straight into your own database model. Do not convert to EML first.** Conversion keeps folder names only as directory paths. It loses folder IDs and types, categories, flags, the conversation index and calendar details. It has also caused real bugs in other tools. Produce EML or PDF only when a user exports. If you choose an EML-based platform anyway, store the MAPI properties next to each message.
- **Most "decryption" is not real decryption.**
  - **What open-source readers handle with no key:** the PST password is only a checksum, and PST "encryption" is fixed scrambling. libpff reads through both ([MS-PST §4.2](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/a1b4b061-398d-4252-8593-1e42c0908ac6)).
  - **Where you need real keys:**
    - S/MIME mail needs the users' private keys.
    - Rights-protected (IRM) mail needs the rights service that protected it:
      - your Microsoft 365 tenant for Azure RMS or Purview mail
      - the old on-premises AD RMS server, or its keys, for mail from the Exchange 2010/2013 era
      - mail protected by another organisation cannot be decrypted
    - PSTs encrypted with Windows Information Protection (WIP) need Outlook on a machine that still has the WIP keys.
    - Password-protected attachments need the password.
  - The tool should detect and count these items, and decrypt only with keys you are allowed to use.
- **Search engine: [OpenSearch](https://github.com/opensearch-project/OpenSearch) 3.x (Apache-2.0).**
  - It gives boolean and phrase search, filters with counts, deep paging and vector search.
  - It also gives [document-level security](https://docs.opensearch.org/latest/security/access-control/document-level-security/), [audit logs](https://docs.opensearch.org/latest/security/audit-logs/index/) and single sign-on for free.
  - Meilisearch is simpler, but its [documented limits](https://www.meilisearch.com/docs/learn/resources/known_limitations) hurt investigation searches: it reads only 10 query words and returns 1,000 hits by default.
  - Elasticsearch [charges for document-level security](https://www.elastic.co/subscriptions).
- **Classify in layers. Every result becomes a filter in the user interface.**
  1. Free, exact signals first: threads, duplicates, sender domains, internal versus external mail, item type, the users' own Outlook categories, language, and newsletters or auto-replies.
  2. Then analyst rules and personal-data detection with [Presidio](https://github.com/data-privacy-stack/presidio).
  3. Then local machine learning: embeddings, topics and few-shot categories.
  4. Last, and optional, a local large language model (LLM), run only on de-duplicated threads.
- **Copy ideas from these projects:**
  - **Datashare:** crash-tolerant PST parsing with "expected / emitted / failed" counts, a thread view and multi-user roles.
  - **[ePADD](https://github.com/ePADD/epadd):** word lists and merging one person's many addresses.
  - **[Paperless-ngx](https://raw.githubusercontent.com/paperless-ngx/paperless-ngx/main/docs/advanced_usage.md):** it learns tags from user corrections.
  - **[IPED](https://raw.githubusercontent.com/sepinf-inc/IPED/master/iped-parsers/iped-parsers-impl/src/main/java/iped/parsers/mail/LibpffPSTParser.java):** it runs libpff in a separate process.
  - **[pff-tools](https://github.com/avranju/pff-tools):** a minimal libpff-to-search-index example.
- **What to avoid:**
  - **As your only PST parser:** java-libpst, pst-extractor and go-pst.
  - **[MinIO](https://raw.githubusercontent.com/minio/minio/master/README.md):** the repository now says "THIS REPOSITORY IS NO LONGER MAINTAINED".
  - **Upstream OCCRP Aleph:** it was sunset in December 2025.
- **Buy instead of build in one case:** most PSTs belong to current or former Microsoft 365 users, you have E5 licences (or E3 plus an E5 Compliance / eDiscovery add-on for the people involved), and cloud storage is allowed.
  - Microsoft's free [PST Import](https://learn.microsoft.com/en-us/purview/importing-pst-files-to-office-365) plus [Purview eDiscovery Premium](https://learn.microsoft.com/en-us/purview/edisc) then gives threading, near-duplicates, tagging and IRM decryption with no code.
  - Build when PSTs have no owner, when data must stay on-premises, or when custom classification is the goal.
- **Start with Phase 0:** survey the header of every file, and compare parsers on a sample of your real PSTs. Use Microsoft's MFCMAPI folder counts as an independent reference. The mix of file types, sizes and encryption decides several later choices.
- **Get written authorisation before opening other people's mailboxes, and before Phase 0 reads any content.** You need a legal basis, a data-protection impact assessment, and rules on who may see what.

---

## 2. How Outlook stores data and what "decrypting" really means

### 2.1 Words used in this report

| Term | Meaning |
|---|---|
| **PST** | Outlook data file. One file holds mail, calendar, contacts, tasks and notes. |
| **OST** | Offline copy of an Exchange or Microsoft 365 mailbox, kept by classic Outlook. |
| **MAPI property** | A named field that Outlook stores for each item, such as the sender's SMTP address, categories or importance. There are hundreds. |
| **ANSI / Unicode PST** | The old 8-bit format (up to about 2 GB) and the current format. |
| **S/MIME** | Certificate-based signing and encryption of single emails. |
| **IRM / RMS / Purview Message Encryption** | Microsoft rights management. A protected email opens only with permission from the organisation's Microsoft service. |
| **WIP** | Windows Information Protection, a retired Windows feature that could encrypt files. |
| **Facet** | A filter that shows each value with a count, for example "Sender domain: example.com (1,204)". |
| **OCR** | Optical character recognition: reading text from scans and images. |
| **NER** | Named-entity recognition: finding names of people, organisations and places in text. |
| **Embedding** | A list of numbers that represents the meaning of a text. Used for "find similar" and meaning-based search. |
| **LLM** | Large language model. |
| **Copyleft licences** | **GPL:** you must share source only if you *distribute* the software. **LGPL:** the same, but only for the library itself. **AGPL:** you must also share your modified source with users who reach it over a network. **RPL-1.5:** you must share changes even for internal deployment. |

### 2.2 PST versus OST, and file versions

Every file starts with a header that says what kind of file it is ([MS-PST HEADER](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/c9876f5a-664b-46a3-9887-ba63f113abf5)).

| File kind | How to recognise it | Notes |
|---|---|---|
| ANSI PST (old format) | Header version (wVer) 14 or 15 | Default maximum is 2,075,149,312 bytes (about 1.93 GB), with a hard 2 GB ceiling ([Microsoft](https://learn.microsoft.com/en-us/microsoft-365-apps/outlook/data-files/configure-size-limit-outlook-data-files)). Files near this size may be cut off or damaged. 8-bit text needs the right codepage. |
| Unicode PST | wVer 23 | Default size limit is 50 GB in Outlook 2010–2016 and 20 GB in 2003/2007. The limit can be raised. |
| OST | Client signature "SO" (a PST says "SM") | Same internal structure as a PST ([libyal PFF format doc](https://raw.githubusercontent.com/libyal/libpff/main/documentation/Personal%20Folder%20File%20(PFF)%20format.asciidoc)). |
| OST from Outlook 2013 and later | wVer 36: 4 KB pages and zlib-compressed blocks | **Not described** in Microsoft's [MS-PST] specification. libyal's documentation is the reference. |
| File written by an Outlook that supports WIP | wVer 37 | The data *may* be WIP-encrypted. The real flag is the encryption field (bCryptMethod) = 0x10. readpst, java-libpst, pst-extractor, XstReader and Microsoft's outlook-pst all **refuse** wVer 37 at the version check, so they fail loudly. **libpff is the uncertain case.** Its code maps the header to the 4K-OST layout, which probably misparses, and it refuses crypt method 0x10 at block decryption. Nobody has tested which happens first. Quarantine these files at triage. |

**What to know about OSTs:**
- An OST is a cache. Microsoft says OST items are "always copies of items that are saved on a mail server" ([Microsoft](https://support.microsoft.com/outlook/open-or-import-items-from-an-offline-outlook-data-file-ost)).
- An OST is often **incomplete**. The default "Mail to keep offline" setting depends on disk size ([Microsoft](https://learn.microsoft.com/en-us/troubleshoot/outlook/user-interface/only-subset-items-synchronized)):
  - 1 month on disks of 32 GB or less
  - 3 months on disks up to 64 GB
  - 12 months on larger disks

  Calendar, contacts and tasks are not limited.
- Outlook opens an OST only through the profile that created it. That is an Outlook check, not encryption. Open-source readers read OSTs directly.
- **Flag these OST cases during processing:**
  - Items downloaded as headers only: a size is set, but there is no body or attachment data.
  - The "Sync Issues", "Conflicts" and "Local Failures" folders.
  - Cached shared or delegate mailboxes.
  - IMAP-account OSTs (Outlook 2013 and later).
  - Add a facet "OST partial window", taken from the oldest and newest mail in each folder.
- If the server mailbox was deleted, an OST may be the **only** copy left. Process it fully in that case.
- New Outlook for Windows has **no OST** ([Microsoft](https://support.microsoft.com/outlook/turn-on-cached-exchange-mode)). Its offline data is browser storage under `%LocalAppData%\Microsoft\olk` ([Microsoft](https://learn.microsoft.com/en-us/microsoft-365-apps/outlook/get-started/virtualized-desktop-infrastructure)), and no PST reader can read it.
- If a mailbox still exists on the server, export it from the server. You will get more data than from an old OST.

**How large can a PST or OST be?** ([Microsoft](https://learn.microsoft.com/en-us/microsoft-365-apps/outlook/data-files/configure-size-limit-outlook-data-files))

| Format | Default maximum | Notes |
|---|---|---|
| ANSI PST/OST (Outlook 97–2002 format) | 1.933 GB (2,075,149,312 bytes) | Hard 2 GB ceiling. A file near this size is often cut off or damaged. |
| Unicode PST/OST, Outlook 2003 and 2007 | 20 GB | Set by the `MaxLargeFileSize` registry value, in MB. |
| Unicode PST/OST, Outlook 2010 and later (including Microsoft 365 Apps) | 50 GB | Microsoft documents 50 GB as the top of the valid range. Larger files still exist in practice, after the registry limit was raised; community reports mention 50–85 GB files. The Unicode format uses 64-bit offsets, so the format itself has no practical ceiling. |
| Microsoft 365 PST Import | 20 GB per PST recommended | Advice for performance, not a hard limit (Section 10.2). |

**For the tool:** plan for files of **50–100 GB**, and set no fixed limit in the software. Free disk space is the real limit. Each file needs:
- about 1× its size for the stored original
- roughly another 0.5–1.5× for extracted attachments, text and the index (rough, measure in Phase 0)

Upload files over about 20 GB through a server folder instead of the browser.

### 2.3 The layers of "encryption"

| Layer | What it really is | Can open source read it? | What you need |
|---|---|---|---|
| **1. PST "compressible" or "high" encryption** (bCryptMethod 0x01 or 0x02) | Fixed scrambling with no key. Microsoft's spec says it gives "no additional security beyond data obfuscation" ([MS-PST 4.1](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/798f15fa-2e4f-4597-9059-ffe7895cd7b8)). | **Yes:** libpff, readpst and Microsoft's outlook-pst. XstReader also does, but may have a bug in "high" mode for block IDs above 0xFFFF, so test it. **No:** java-libpst, pst-extractor and go-pst refuse "high". | Nothing. |
| **2. PST password** | A CRC-32 checksum stored in the file. Only Outlook's screen checks it. It is "not used as a key" ([MS-PST 4.2](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/a1b4b061-398d-4252-8593-1e42c0908ac6)). | **Yes.** libpff, readpst, XstReader and [Aspose](https://docs.aspose.com/email/net/working-with-pst-password-protection/) all read past it. | Nothing technical. The spec says readers "MUST enforce" the check, so record who authorised reading each file. |
| **3. WIP encryption** (bCryptMethod 0x10) | Real encryption by a retired Windows feature. It was [deprecated in July 2022](https://learn.microsoft.com/en-us/windows/win32/devnotes/windows-information-protection-api) and removed in Windows 11 24H2. | **No open-source reader.** On real WIP files (wVer 37), readpst, java-libpst, pst-extractor, XstReader and outlook-pst refuse the file because of its version. Silent garbage is possible only if crypt method 0x10 appears with a version they accept. The spec does not describe that case. libpff's behaviour is untested (see 2.2). | Outlook on a machine that still has the WIP keys. Inspect with [MFCMAPI](https://github.com/microsoft/mfcmapi). An [EFS Data Recovery Agent certificate](https://learn.microsoft.com/pt-pt/windows/security/information-protection/windows-information-protection/create-and-verify-an-efs-dra-certificate) *may* help (not verified for PSTs). |
| **4. S/MIME** | Encryption of a single message. The body sits in a CMS blob (`smime.p7m`). | **Signed-only mail:** yes, no key needed. **Encrypted mail:** only with the key. | The recipient's private key: a PFX export, or a key archived in AD Certificate Services and recovered by a Key Recovery Agent ([Microsoft](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-server-2008-r2-and-2008/ee449478(v=ws.10))). |
| **5. IRM / RMS / Purview Message Encryption** | A wrapper email with a `message.rpmsg` attachment. The content key comes from the tenant's rights service ([MS-OXORMMS](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxormms/)). | **No production-grade open-source decryptor.** The only open demo, [bored-engineer/rms](https://github.com/bored-engineer/rms), answers "should I use this in production?" with "Absolutely not under any circumstances". | It depends on who protected the mail.<br>**(a) Azure RMS / Purview, your own tenant.** Use one of these Microsoft routes:<br>• [Purview eDiscovery](https://learn.microsoft.com/en-us/purview/edisc-decryption) with the RMS Decrypt role<br>• the free but closed [MIP SDK](https://learn.microsoft.com/en-us/information-protection/develop/concept-email) with an RMS [super user](https://learn.microsoft.com/en-us/purview/encryption-super-users)<br>• Microsoft's documented "sub-PST + [Set-FileLabel](https://learn.microsoft.com/en-us/powershell/module/purviewinformationprotection/set-filelabel)" procedure<br>The tenant must still exist.<br>**(b) On-premises AD RMS** (common in the Exchange 2010/2013 era). You need the AD RMS cluster and its super-users group, or its keys (TPD) migrated into Azure RMS. **Purview cannot decrypt it.**<br>**(c) Another organisation.** It cannot be decrypted. |
| **6. PGP** | multipart/encrypted ([RFC 3156](https://www.rfc-editor.org/rfc/rfc3156)) or inline PGP. The Outlook add-in GpgOL stores it in an attachment ([GnuPG wiki](https://wiki.gnupg.org/GpgOL/MessageConversion?action=raw)). | **Yes, with the keys:** GnuPG, Sequoia `sq` or [python-gnupg](https://github.com/vsajip/python-gnupg). | Private keys and passphrases. |
| **7. Encrypted attachments** | Password-protected Office, PDF, ZIP or 7z files, and IRM-protected Office files. | **Detecting:** yes. **Decrypting:** only with the password, using [msoffcrypto-tool](https://github.com/nolze/msoffcrypto-tool), [pikepdf](https://pikepdf.readthedocs.io/en/latest/topics/security.html) or 7-Zip. IRM Office files need the MIP SDK. | Passwords the organisation is allowed to use. Do not crack passwords. |

**S/MIME details that matter for code** ([MS-OXOSMIME](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxosmime/58b44f9e-af38-4068-b100-fcfc8fae91a1)):
- **Encrypted or opaque-signed mail** has no body and one attachment holding the CMS blob. The attachment type is `application/pkcs7-mime`, `application/x-pkcs7-mime`, or `octet-stream` with a `.p7m` name.
- **Clear-signed mail** keeps the whole signed MIME message in one attachment. The real attachments are *inside* it, so naive extractors lose them.
- **Detect by the end of the message class, not the start.** Match the endings "SMIME" or "SMIME.MultipartSigned", and also inspect the attachment. A simple "starts with IPM.Note.SMIME" test misses classes such as `IPM.Note.Receipt.SMIME` and GpgOL's `IPM.Note.InfoPathForm.GpgOL.SMIME.MultipartSigned`.
- **Very old PSTs** may use the legacy classes `IPM.Note.Secure` (encrypted) and `IPM.Note.Secure.Sign` (signed). Send them to the same CMS check. Flag any that do not parse as CMS as "legacy secure class".
- **Tool limits:**
  - [pyca/cryptography](https://raw.githubusercontent.com/pyca/cryptography/main/CHANGELOG.rst) decrypts only AES-CBC content with RSA PKCS#1 v1.5 key transport. Use version 50.0.0 or later because of CVE-2026-69247.
  - Old 3DES or RC2 mail needs [OpenSSL `cms`](https://docs.openssl.org/3.0/man1/openssl-cms/), [M2Crypto](https://pypi.org/project/M2Crypto/) or Bouncy Castle/[MimeKit](https://github.com/jstedfast/MimeKit).
  - In OpenSSL 3, RC2 and single DES live in the ["legacy" provider](https://docs.openssl.org/3.0/man7/OSSL_PROVIDER-legacy/).
  - Old Windows PFX files may need `openssl pkcs12 -legacy`.
- **Bulk decryption:** the small MIT tool [enigma](https://github.com/McFlip/enigma) decrypts S/MIME in PSTs in bulk, using escrowed keys.

**Purview decryption limits** ([Microsoft](https://learn.microsoft.com/en-us/purview/edisc-decryption)):
- It decrypts only Microsoft encryption that your own organisation applied.
- It does not decrypt S/MIME or third-party encryption.
- It does not decrypt Double Key Encryption, HYOK or on-premises RMS.
- **The mailbox owner must have had access** to the protected content. If you import a PST into someone else's mailbox, or into a shared mailbox, decryption may fail. Import each PST into the mailbox of a person who could read it.
- It decrypts top-level items only. Encrypted items inside attached `.msg` or `.zip` files stay encrypted.

### 2.4 What this means for the design

- **Read the header first, before any parser runs.** Record the file kind, version, encryption field, password flag and size. Put files with bCryptMethod 0x10, wVer 37 or unknown values in quarantine. Most parsers refuse them, and libpff's behaviour on them is unknown. The check is cheap and covers both risks.
- **Plan a "Windows MAPI lane" for quarantined files.** Count files by (wVer, bCryptMethod) in Phase 0. wVer 37 files with crypt method 0 or 1 are probably not WIP-encrypted. Test libpff on them in a sandbox and compare the result with MFCMAPI. Send the rest to a Windows desk with one of these:
  - Outlook plus MFCMAPI or Redemption, exporting MSG files
  - an Aspose.Email trial
  - the Microsoft 365 PST Import route
- **Handle cryptography per message, not per file.**
  - Detect each protected message.
  - Decrypt it only with authorised keys.
  - Keep the original ciphertext.
  - Mark the status: decrypted, signed-valid, or protected-unresolved.
- **Log every decryption:** who did it, which key was used, when, and the hashes before and after.

### 2.5 Authorisation note

- Every batch of files needs a written legal basis and a defined scope.
  - **Example:** the UK ICO's [guidance on monitoring workers](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/employment/monitoring-workers/data-protection-and-monitoring-workers/) asks for a data-protection impact assessment before monitoring email. It also says employee consent is unlikely to be a valid basis.
  - Rules differ by country, so get local legal sign-off.
- **Private keys:**
  - Keep private keys (PFX files) in a secrets vault.
  - Limit who can use them.
  - Log every use.
- Record the decision to bypass PST passwords.
- Agree rules for privileged material, HR material and personal mail, and agree when processed data is deleted.

---

## 3. Ways to read PST data

### 3.1 Comparison table

The fact-checker verified licence, maintenance and OST status in December 2026.

| Approach / library | Language | Licence | Maintained? | OST support | Fidelity notes | Best for |
|---|---|---|---|---|---|---|
| **[libpff / pypff / pffexport](https://github.com/libyal/libpff)** | C, with Python wheels for CPython 3.10–3.15 | LGPL-3.0+ | **Yes.** Commit 2026-12-05. Release 20261030 is marked "pre-release" on GitHub and is on PyPI since 2026-11-08. Calls itself "alpha". | **Yes:** ANSI, Unicode, and 2013+ 4K compressed OSTs | Decodes both scrambling modes and ignores the password. Recovers deleted and orphan items with `pffexport -m recovered`; Python exposes only orphan items. No EML output. Calendar recurrence only as text, not as a binary rule. Decompresses RTF but does not extract the HTML inside it. Use ≥20261030 ([#170](https://github.com/libyal/libpff/issues/170)). pffexport 20261030 cuts off attachment names ([#174](https://github.com/libyal/libpff/issues/174)); the fix is on the main branch only. **Untested on wVer 37 / WIP** (see 2.2): quarantine those files. | **Primary engine** |
| **[libpst / readpst](https://www.five-ten-sg.com/libpst/)** ([mirror](https://github.com/pst-format/libpst)) | C command-line tool, plus GPL Python bindings | GPL-2.0+ | **Dormant.** Last release 0.6.76 (2021). Last commit 2025-01-22. | Yes; 2013 OSTs since 0.6.71 (2017) | Both scrambling modes. Writes mbox, EML, MSG, ICS and VCF. **Skips the folder "Deleted Items" unless you pass `-D`.** `-D` is not recovery. Loses most MAPI metadata. Invents headers for sent mail. Rejects wVer 37 (so it fails loudly on real WIP files). | Cross-check, fallback and EML export. Run it as a separate process. |
| **[Microsoft outlook-pst](https://github.com/microsoft/outlook-pst-rs)** | Rust | MIT | **Yes.** 1.2.0 (2026-03-17), commit 2026-12-02. Open parsing bugs filed in November 2026. | **No OST at all** (requires the "SM" signature) | Clean-room implementation of the spec. Strict header checks, so damaged or SCANPST-repaired files are likely refused. No EML ([#38](https://github.com/microsoft/outlook-pst-rs/issues/38)). Read-only. | Reference ("oracle") for healthy PSTs; Rust teams |
| **[ys-outlook-parser](https://github.com/Yamato-Security/ys-outlook-parser)** | Rust | RPL-1.5 (some parts also MIT) | Yes, commits to 2026-12-06 | Yes, including 4K OSTs | Fuzz-tested. Self-reported: 0 unexplained differences against pypff on 66 public files. Reads hidden folder items and embedded messages that pypff does not. No deleted-item recovery. | Test reference only, unless your lawyers accept RPL |
| [outlook-pst-ost](https://crates.io/crates/outlook-pst-ost) | Rust | MIT | 1.3.0 (2026-11-03) | Adds 4K OSTs | Temporary fork. Reported to misread 4K heap IDs. | Watch |
| **[XstReader.Api](https://github.com/iluvadev/XstReader)** (fork) | C# (.NET Standard 2.0) | MS-PL | **Dormant** since 2023-04-02 | Yes, including 4K OSTs | Both scrambling modes, but there is a **possible key bug** in "high" mode for block IDs above 0xFFFF ([NDB.cs](https://raw.githubusercontent.com/iluvadev/XstReader/master/src/XstReader.Api/NDB.cs)); test it first. Rejects wVer 37. On Windows it can decrypt S/MIME with certificates in the user's store. | .NET teams; desktop checks |
| [ParoIT.PSTFileFormat](https://github.com/paro-it-de/pstfileformat-ng) | C# .NET 8 | LGPL-3.0 | New fork. NuGet 1.4.0, push 2026-12-09, 0 stars. | Unicode OSTs including 4K (experimental) | Can **write** PSTs. No ANSI. No WIP. | .NET work that must write PSTs |
| **[java-libpst](https://github.com/rjohnsondev/java-libpst)** | Java | Dual Apache-2.0 / LGPL (README.txt) | **Dormant.** Commit 2022-07-12; Maven 0.9.3 (2016). | 2013 OSTs (by guessing) | **Throws an error on "high" mode.** Rejects wVer 37 at the version check. It does not test for crypt method 0x10, but the spec does not describe 0x10 with any version it accepts. Open issue on files of 4 GB or more ([#97](https://github.com/rjohnsondev/java-libpst/issues/97)). No recovery. | JVM-only teams. Never the only parser. |
| [Apache Tika](https://tika.apache.org/) PST parsers | Java (REST server) | Apache-2.0 | Yes: 4.3.0 (December 2026). Still pins java-libpst 0.9.3 ([pom](https://raw.githubusercontent.com/apache/tika/main/tika-parent/pom.xml)). | Same as java-libpst, or external readpst | Same gaps as java-libpst | **Attachment text**, not PST reading |
| [pst-extractor](https://github.com/epfromer/pst-extractor) | TypeScript / Node.js | MIT | 1.12.0 (2026-01-07) | 2013 OSTs | Refuses "high" mode. "Does NOT work with corrupt PST files." Large-file issue [#41](https://github.com/epfromer/pst-extractor/issues/41) is still open. Pass a file path, not a Buffer (a Buffer caps near 2 GB). | Small PSTs in Node |
| [go-pst](https://github.com/mooijtech/go-pst) | Go | v6 Apache-2.0 (v5 AGPL, v1 MIT) | **Unmaintained** ([#48](https://github.com/mooijtech/go-pst/issues/48)); last commit 2023-09-07 | No 4K OSTs | No "high" mode | Avoid |
| [outlook-pst-go](https://github.com/grokify/outlook-pst-go) | Go | MIT | v0.1.0 (2026-05-16), 0 stars | No 4K OSTs | Its README says it reads no password-protected PSTs and does no RTF decompression. Its documents contradict each other. | Watch |
| [Aspose.Email](https://products.aspose.com/email/) | .NET, Java, C++, Python (via .NET) | Commercial | About monthly releases (26.11 on 2026-11-27) | Reads OSTs. [Cannot convert OST 2013/2016 to PST](https://docs.aspose.com/email/python-net/read-and-convert-outlook-ost-files/). | Full MAPI model. Reads password-protected PSTs. Docs warn about [performance on large PSTs](https://docs.aspose.com/email/net/working-with-large-pst-files/). | Commercial backup; writing PSTs |
| Outlook's own MAPI ([MFCMAPI](https://github.com/microsoft/mfcmapi), Redemption, Outlook COM) | Windows only | MFCMAPI MIT; Redemption commercial | MFCMAPI release 2026-12-03 | Whatever Outlook can open | Exact "ground truth". Microsoft [does not support unattended server-side Office automation](https://support.microsoft.com/kb/257757/en-us). | Desk tool for edge cases (wVer 37, WIP) and for checking values |
| *Convert first* (readpst or pffexport to files) | Any | — | — | — | Fast to prototype but loses data; see 3.4 | Export and fallback only |

**Other projects seen:**
- **[pff-tools](https://github.com/avranju/pff-tools)** (MIT, last commit 2025-08-02): Rust bindings for libpff, plus a command-line tool that indexes mail into Meilisearch. A small reference for the same pipeline.
- **[libratom](https://github.com/libratom/libratom)** (MIT): stale since 2022, and pins a 2022 libpff fork.
- **[artemis](https://github.com/puffycid/artemis)** (MIT, Rust): has an OST module. PST support is incomplete, and encrypted files are not supported.
- **[pstreader](https://github.com/Jmcleodfoss/pstreader)** (MIT, Java) and **[pstconv](https://github.com/cjmach/pstconv)** (Apache-2.0, a converter built on java-libpst).
- **[Independentsoft PST .NET](https://www.independentsoft.de/pst/index.html)** (commercial).
- **Microsoft's 2010 [pstsdk](https://github.com/enrondata/pstsdk)** (historical) and **[PST-Parser](https://github.com/dancash/PST-Parser)** (archived 2017).
- **[dfirlabs/pst-specimens](https://github.com/dfirlabs/pst-specimens):** a set of test files.

### 3.2 Traps found in the research

1. **readpst without `-D`** silently drops the folder named "Deleted Items" ([readpst.c](https://raw.githubusercontent.com/pst-format/libpst/main/src/readpst.c)). Any count comparison will then be wrong.
2. **libpff before 20261030** could lose most of a large file. In the bug report, an 8.6 GB file showed only 156 of 833 folders and 5,218 of 30,528 messages. The bug hit some file sizes just over a multiple of an internal block-tree span ([#170](https://github.com/libyal/libpff/issues/170)). This shows why you must **reconcile counts**.
3. **WIP files (wVer 37):** readpst, java-libpst, pst-extractor, XstReader and outlook-pst refuse them loudly. libpff's behaviour is untested and may be a silent misparse. Check the header first and quarantine them.
4. **Microsoft's Rust crate** rejects all OSTs, and probably also files repaired by SCANPST. Do not plan it as the fallback after libpff fails.
5. **Never run SCANPST.EXE on originals.** It changes the file ([Microsoft](https://support.microsoft.com/office/repair-outlook-data-files-pst-and-ost-25663bc3-11ec-4412-86c4-60458afc5253)). Run it only on a copy, as a last resort, and label the output "repaired".
6. **RTF-only bodies** need two steps:
   - First, decompress the RTF ([compressed_rtf](https://github.com/delimitry/compressed_rtf), MIT; or libpff).
   - Then extract the HTML wrapped inside the RTF ([RTFDE](https://github.com/seamustuohy/RTFDE), LGPL-3.0; [MS-OXRTFEX](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxrtfex/4f09a809-9910-43f3-a67c-3506b09ca5ac)).
7. **Old ANSI PSTs** store 8-bit text. Decode it with PidTagMessageCodepage, and fall back to the folder codepage ([MS-OXCMSG](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxcmsg/131c2a0f-7745-4f0c-ba39-ab6bde82626b)). If both fail, use a default per custodian.
8. **Attachments "by reference" or "web reference" are not in the PST.** Only a path or URL is stored ([PidTagAttachMethod](https://learn.microsoft.com/en-us/office/client-developer/outlook/mapi/pidtagattachmethod-canonical-property)). Embedded emails need recursion.
9. **Calendar recurrence** is a binary blob ([MS-OXOCAL](https://learn.microsoft.com/en-us/office/client-developer/outlook/mapi/how-to-read-and-parse-a-recurrence-pattern)). You must parse it yourself. [extract-msg](https://github.com/TeamMsgExtractor/msg-extractor) (GPL-3.0) and pst-extractor contain reference code.
10. **Old Exchange senders** appear as internal X500 addresses. Use [PidTagSenderSmtpAddress](https://learn.microsoft.com/en-us/office/client-developer/outlook/mapi/pidtagsendersmtpaddress-canonical-property) when it exists.

### 3.3 Recommended reader per technology stack

- **Recommended overall (Python):**
  - pypff (`libpff-python` ≥20261030) for reading.
  - compressed_rtf + RTFDE for bodies.
  - [tnefparse](https://github.com/koodaamo/tnefparse) for `winmail.dat`.
  - Tika for attachment text.
  - `readpst -D` as a separate process, for cross-checks and fallback.
  - Optionally extract-msg (GPL-3.0) for uploaded `.msg` files, and as reference code for recurrence. Run it as a separate process if the worker might ever be distributed.
  - `pffexport -m recovered` (built from main) as a separate process, for deleted-item recovery. Or call the C function `libpff_file_recover_items` through ctypes/cffi.
- **Java/JVM:**
  - Use Tika for attachment text.
  - For PST reading, call a pypff or pffexport sidecar, or Tika's [LibPstParser](https://tika.apache.org/4.0.0/api/org/apache/tika/parser/microsoft/libpst/LibPstParser.html), which calls readpst.
  - Do not rely on java-libpst alone.
- **.NET:**
  - XstReader.Api, after you test "high"-mode files, plus [MsgReader](https://github.com/Sicos1977/MSGReader) (MIT).
  - ParoIT if you must write PSTs (it has no ANSI support).
  - Aspose.Email as the commercial option.
- **Node / TypeScript:** pst-extractor for small files only. For real archives, use a Python/libpff worker behind a queue.
- **Go:** there is no trustworthy native library. Call pffexport or readpst as subprocesses, or use a Python sidecar.
- **Rust:**
  - libpff through pff-tools bindings, which keeps OST support.
  - Or Microsoft outlook-pst for PSTs plus outlook-pst-ost for OSTs.
  - ys-outlook-parser only if RPL is approved.

### 3.4 Read with a library, or convert to EML first?

**Decision: read with a library into your own model. Use conversion only for export, fallback and cross-checks.**

- **Conversion loses Outlook data:**
  - folder identity: the folder name survives only as a directory path; IDs, folder types, hidden and search folders, and names that are not valid file names are lost
  - categories, flags and read state
  - conversation index
  - MAPI-only properties
  - exact recipient types
  - calendar detail
  - recovered items

  The converters do not even agree with each other:
  - pffexport writes its own folder layout, not EML.
  - readpst invents MIME headers.
  - Microsoft's crate has no EML output at all.
- **Real-world warning:** Open Archiver's own release notes record two PST-to-EML bugs ([releases](https://github.com/LogicLabs-OU/OpenArchiver/releases)):
  - invalid MIME, fixed in 0.5.2
  - all recipients written to "To" (losing Cc and Bcc), fixed only in v0.7.0
- **readpst never recovers deleted items**, and by default it hides "Deleted Items".
- **When converting is fine:**
  - quick prototypes
  - feeding an existing mbox/EML tool
  - user downloads
  - a second opinion when the library fails on a file

  Generate EML on demand from your own model, for example with Python's `email` package.

---

## 4. Existing open-source platforms

### 4.1 Comparison table

The fact-checker verified licence and status in December 2026.

| Project | Licence | Status | PST read via | Search / UI strengths | Classification features | Fork-ability | Verdict |
|---|---|---|---|---|---|---|---|
| **[ICIJ Datashare](https://github.com/ICIJ/datashare)** | AGPL-3.0 | Active: 21.29.0 (2026-12-07) | java-libpst plus ICIJ's [ResilientOutlookPSTParser](https://raw.githubusercontent.com/ICIJ/extract/master/extract-lib/src/main/java/org/icij/extract/parser/ResilientOutlookPSTParser.java). No "high" mode. The docs suggest splitting with `readpst -e -D` ([scenarios](https://icij.gitbook.io/datashare/server-mode/indexing/scenarios.md)). | Boolean and fuzzy search, facets, email thread view, multi-user roles, OAuth2, batch search, tags, OCR. Parsed a 48 GB mailbox under a 6 GB heap ([tuning](https://icij.gitbook.io/datashare/server-mode/indexing/tuning.md)). **No browser upload in server mode.** | NER. Its "CATEGORIZE" step is **file type only**. | Large Java + Vue code; plugins | **Trial / borrow ideas.** The best "deploy as is" choice for investigation, placed behind your own intake service. |
| **[Open Archiver](https://github.com/LogicLabs-OU/OpenArchiver)** | AGPL-3.0 core, plus a paid Enterprise edition | Active: v0.7.0 (2026-12-03) | pst-extractor: no "high" mode, [no password-protected PSTs](https://docs.openarchiver.com/user-guides/email-providers/pst.html), OST not documented | Email-style user interface, browser upload, filters on sender, recipient, date and attachments, thread discovery, de-duplication, integrity hashes | None. Audit log, legal hold, retention and SSO are **Enterprise-only** ([docs](https://docs.openarchiver.com/)). Encryption at rest: the README says it is free, but the website says it is Enterprise. | Modern TypeScript (SvelteKit, Express, BullMQ, Meilisearch); easiest code to read | **Alternative fork base** (Section 5.6) |
| [OpenAleph](https://github.com/openaleph/openaleph) | MIT core; ingest-file, search and ftm-analyze are AGPL | Active: 5.4.1 (2026-12-02) | [`readpst -e -D -8 -cv`](https://raw.githubusercontent.com/openaleph/ingest-file/main/ingestors/email/outlookpst.py) with a 12-hour timeout. Partial output is indexed, but the file is still marked failed. | Upload into private investigations, entity search, cross-referencing | spaCy NER; email, phone and IBAN extraction; language | Python; heavy stack | **Borrow ideas** (ingest pattern) |
| [OCCRP Aleph](https://github.com/alephdata/aleph) | MIT / AGPL | **Sunset:** maintenance ended 31 December 2025; ingest-file archived. [Aleph Pro](https://www.occrp.org/en/announcement/aleph-pro-frequently-asked-questions-on-the-future-of-occrps-investigative-data-platform/) is not open source. | readpst | — | — | — | **Avoid** (use OpenAleph) |
| [ePADD](https://github.com/ePADD/epadd) | Apache-2.0 | Active: v11.1.5 (2026-12-02) | Only through the paid Emailchemy add-on, or convert to mbox first | Single-user desktop app (browser on the local machine) | Word lists, regex review for personal data, entities, merging correspondents, labels, restrictions | Java | **Borrow ideas** (classification user interface) |
| [IPED](https://github.com/sepinf-inc/IPED) | GPL-3.0+ | Active: 4.3.1 (2026-03-29); commit 2026-12-09 | Runs `pffexport` (libpff) out of process, alongside java-libpst | Desktop forensic interface; web API | Categories, OCR, NER, hashing | Heavy Java | **Borrow ideas** (parser isolation) |
| [FreeEed](https://github.com/shmsoft/FreeEed) | Apache-2.0 code, but binaries come under the Scaia [EULA](https://raw.githubusercontent.com/shmsoft/FreeEed/master/EULA.txt) with an activation key | Active: v10.8.8 (2026-11-18) | readpst on Linux; commercial JPST on Windows | Review interface (dated) | Commercial AI layer | Mixed licensing | **Read its [PST decision record](https://raw.githubusercontent.com/shmsoft/FreeEed/master/docs/decisions/processing-engine.md)**; do not fork |
| [Hoover (legacy)](https://github.com/liquidinvestigations/hoover-snoop2) | MIT | Low activity: snoop2 2025-01-28; search 2024-09-26 (Elasticsearch 6) | readpst | Filters, tags, batch search | NER, translation, **PGP decryption with keys** | Its admin site logs every visitor in as "root" by design | Borrow ideas only |
| [Hoover4](https://github.com/liquidinvestigations/hoover4) *(not re-checked by the fact-checker)* | AGPL-3.0 | New: commits to 2026-11-30; no releases | PST support not stated | Modern filters, email reply graph, AI chat with cited sources | Entities, "red flags"; needs a GPU | Very small community | Watch / user-interface reference |
| [Bichon](https://github.com/rustmailer/bichon) | AGPL-3.0, plus Pro and Enterprise editions | Active: 2.4.8 (2026-12-07) | A fork of Microsoft's outlook-pst crate | Single program, threads, filters | None. **Searching inside PDF/Word attachments is Pro-only.** | Rust | Avoid for this need |
| [msgvault](https://github.com/kenn-io/msgvault) | MIT | Active: v0.27.0 (2026-12-08) | go-pst v6, so it probably inherits go-pst's gaps | Web interface, terminal interface, DuckDB analytics, semantic search | — | Built for one person's archive | Borrow ideas |
| [grommunio / gromox](https://github.com/grommunio/gromox) | AGPL-3.0 | Active | `gromox-pff2mt` uses libpff to import into real mailboxes | Outlook-like web client; calendar and contacts are first-class | None | Groupware server | Option for "just browse old PSTs like Outlook". Community reports failures on 50–85 GB PSTs; split those first. |
| [mailpiler](https://github.com/jsuto/piler) | GPL-3.0 | Active: 1.4.9 (2026-06-17) | [No native PST](https://www.mailpiler.org/documentation/importing-emails) | Compliance archive: retention, legal hold, audit, saved searches | None | C / PHP | Avoid for this need |
| [s1t5 mail-archiver](https://github.com/s1t5/mail-archiver) | GPL-3.0 | Active: 2611.3 (2026-11-26) | None (mbox / EML ZIP only) | Multi-user, OIDC | None | .NET | Avoid |
| [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) | GPL-3.0 | Active: v3.5.1 (2026-11-18) | None | Document management | **"Auto" tagging learned from user assignments**, plus rule matchers | Python | **Borrow ideas** (auto-tagging) |
| [Open Semantic Search](https://github.com/opensemanticsearch/open-semantic-search) | GPL-3.0 | Dormant (2025-04; its ETL part since 2022) | readpst | Facets | NER, regex extractors, thesaurus tags | Stale | Borrow plug-in ideas |
| [Autopsy](https://github.com/sleuthkit/autopsy) | Apache-2.0 | 4.23.1 (2026-05-07) | java-libpst | Desktop forensics | Threading, hash sets | — | Spot checks only |
| [bod09/pst-viewer](https://github.com/bod09/pst-viewer) | MIT | 9 stars; commit 2026-12-08 | In-browser pst-extractor fork (rejects "high") | Good rendering of calendar, contacts and tasks | — | Tiny | User-interface reference |
| [Recoll](https://www.recoll.org/pages/features.html) | GPL | Active (1.46.2) | libpff | Desktop search | — | — | Personal use only |
| Benno, [MailArchiva OSS](https://sourceforge.net/projects/openmailarchiva/), frederigi/pstviewer, OpenArchiver-RAG | Licence problems | — | — | — | — | — | **Avoid**:<br>• Open Benno forbids commercial use.<br>• MailArchiva OSS is dead since 2014.<br>• The last two have **no licence file**, so they are not legally reusable. |

### 4.2 Top picks

1. **Trial only, to learn what users want:** Datashare (investigation-grade search) and Open Archiver (Outlook-like archive). Load public test PSTs (EDO Enron), or PSTs whose owners have agreed, on an isolated test machine. OpenAleph is the third option if "high"-mode PSTs matter in the trial: it reads them with readpst, but its stack is heavy and it loses Outlook detail.
2. **Fork base, if you must fork:** Open Archiver. It has the most readable modern code. Replace its PST step (Section 5.6).
3. **Idea sources:**
   - **Datashare:** reconciliation counts and per-message isolation.
   - **IPED:** libpff run out of process.
   - **ePADD:** word lists and identity merging.
   - **Paperless-ngx:** learned tags.
   - **OpenAleph:** handling of partial failures.
4. **Single-purpose tools:**
   - [enigma](https://github.com/McFlip/enigma) for bulk S/MIME decryption with escrowed keys (MIT; tiny; last commit 2024-09-27).
   - bod09/pst-viewer as a reference for how to render calendar and contact items.

### 4.3 What none of them do well

- **Decryption:** S/MIME at scale (only enigma) and IRM/Purview mail (commercial or Microsoft routes only).
- **Large uploads:** reliable, resumable browser upload of 10–50 GB PSTs.
- **Email-native review:**
  - "inclusive" threading, i.e. showing only the last message of each thread branch ([Purview](https://learn.microsoft.com/purview/ediscovery-email-threading), [Relativity](https://help.relativity.com/RelativityOne/Content/Relativity/Analytics/Email_threading.htm))
  - grouping of near-duplicates
  - de-duplication across overlapping PSTs that keeps every location of each copy
- **Calendar, contacts and tasks** as searchable, structured records.
- **Classification** by the office's own categories, learned from user corrections.
- **Loss reporting per PST.** Only Datashare recently added expected / emitted / failed counts.
- **Audit and chain of custody** in fully free editions. Open Archiver and Bichon keep these in paid tiers.

---

## 5. Recommended architecture

### 5.1 Pipeline

```
 [Browser: Uppy] --tus resumable upload--> [tusd]      [Watched drop folder, files > ~20 GB]
                                              |                       |
                                              +-----------+-----------+
                                                          v
 +-------------------------------------------------------------------------------------+
 | 1. UPLOAD & VERIFY   - SHA-256 hash (stored separately), write-once copy            |
 |                      - header triage: PST/OST, ANSI/Unicode/4K, crypt method,        |
 |                        password flag, size  ->  quarantine WIP (0x10) / wVer 37 / ?  |
 +-------------------------------------------------------------------------------------+
                                                          |  job rows in PostgreSQL
                                                          v  queue (Celery+Valkey or Procrastinate)
 +-------------------------------------------------------------------------------------+
 | 2. PARSE  (sandboxed worker: no network, CPU / memory / time limits)                |
 |    stage PST on local NVMe, re-hash -> one long-lived pypff worker per PST,         |
 |    checkpoint per folder in Postgres -> per-item error capture                      |
 |    + "pffexport -m recovered" subprocess (labelled) + "readpst -D" cross-check      |
 |    + reconciliation per folder: expected / emitted / failed                          |
 +-------------------------------------------------------------------------------------+
                                                          v
 +-------------------------------------------------------------------------------------+
 | 3. DECRYPT  (per message, every action audited)                                      |
 |    S/MIME: asn1crypto triage -> OpenSSL / M2Crypto with keys from a vault            |
 |    IRM (message.rpmsg): MIP SDK sidecar, or queue for the Purview route              |
 |    Encrypted attachments: msoffcrypto-tool / pikepdf / 7-Zip with approved passwords |
 |    Otherwise: mark "protected, unresolved" (still searchable by metadata)            |
 +-------------------------------------------------------------------------------------+
                                                          v
 +-------------------------------------------------------------------------------------+
 | 4. NORMALIZE  canonical item record + raw MAPI properties + provenance              |
 |    body: HTML  >  RTF->HTML (compressed_rtf + RTFDE)  >  text (codepage-aware)       |
 |    attachments -> SHA-256 blob store; Tika text; OCR if image-only; ClamAV each      |
 +-------------------------------------------------------------------------------------+
                                                          v
 +-------------------------------------------------------------------------------------+
 | 5. ENRICH & CLASSIFY   L1 deterministic -> L2 rules + PII -> L3 local ML            |
 |                        -> L4 optional local LLM     (each layer writes typed fields) |
 +-------------------------------------------------------------------------------------+
                                                          v
 +-------------------------------------+     +-------------------------------------------+
 | 6. INDEX: OpenSearch 3.x            |     | PostgreSQL: items, labels, cases, jobs,   |
 |    full text, facets, vectors,      |     | errors, append-only audit log             |
 |    document-level security          |     | Blob store: NAS or SeaweedFS (by SHA-256) |
 +-------------------------------------+     +-------------------------------------------+
                         \                           /
                          v                         v
 +-------------------------------------------------------------------------------------+
 | 7. API (FastAPI or Django): permission filters, audit, export (EML / PDF / CSV)     |
 | 8. WEB UI (React/Next.js): search, facets, sort, grid, thread view, safe email      |
 |    viewer, PDF.js + Gotenberg previews, tags, saved searches, dashboards            |
 |    Login: Keycloak (OIDC / SAML, Active Directory)                                  |
 +-------------------------------------------------------------------------------------+
```

### 5.2 Chosen components and licences

| Job | Component | Licence | Why |
|---|---|---|---|
| Upload | [Uppy](https://uppy.io/docs/tus/) + [tusd](https://tus.github.io/tusd/) | MIT / MIT | Resumable uploads survive network drops. tusd [hooks](https://raw.githubusercontent.com/tus/tusd/main/docs/_advanced-topics/hooks.md) check rights before upload and start processing after. |
| Very large files | Watched drop folder (SMB/NFS) | — | The same idea as Open Archiver's "Local Path" and Microsoft's AzCopy |
| Blob storage | NAS file system, or [SeaweedFS](https://github.com/seaweedfs/seaweedfs) (Apache-2.0) / [Garage](https://git.deuxfleurs.fr/Deuxfleurs/garage) (AGPL) | — | Store files by SHA-256 so each one is kept once. Not MinIO (unmaintained). |
| Database | PostgreSQL | PostgreSQL licence | Jobs, item metadata, labels, cases, audit |
| Queue | [Celery](https://github.com/celery/celery) 5.7 + [Valkey](https://github.com/valkey-io/valkey), or [Procrastinate](https://github.com/procrastinate-org/procrastinate) | BSD-3 / BSD-3 / MIT | Mature. Valkey is BSD-licensed, while Redis 8 is tri-licensed. Procrastinate needs only Postgres. |
| PST parsing | libpff/pypff; readpst | LGPL-3.0+; GPL-2.0+ (as a separate process) | Section 3 |
| Bodies | compressed_rtf; RTFDE; tnefparse | MIT; LGPL-3.0; LGPL-3.0 | RTF-only bodies and `winmail.dat` |
| Attachment text | Apache Tika 4.x server; [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) + [Tesseract](https://github.com/tesseract-ocr/tesseract) | Apache-2.0; MPL-2.0; Apache-2.0 | More than 1,000 formats. Tika 4.x parses in crash-isolated child processes. |
| Virus scan | [ClamAV](https://github.com/Cisco-Talos/clamav) (clamd) | GPL-2.0 (separate daemon) | Scan **each extracted attachment**. ClamAV [cannot scan files over 2 GB](https://raw.githubusercontent.com/Cisco-Talos/clamav/main/etc/clamd.conf.sample), so it cannot scan the PST itself. |
| Crypto | [asn1crypto](https://github.com/wbond/asn1crypto), OpenSSL / M2Crypto, msoffcrypto-tool, pikepdf, [oletools](https://github.com/decalage2/oletools); optional MIP SDK sidecar | MIT; Apache-2.0 / BSD-2; MIT; MPL-2.0; BSD; MIP SDK is closed but free | S/MIME, encrypted attachments, IRM |
| Search | OpenSearch 3.x + Dashboards | Apache-2.0 | See 5.3 |
| API | FastAPI or Django | MIT / BSD-3 | Same language as the workers |
| User interface | React/Next.js, [Searchkit](https://github.com/searchkit/searchkit) or [InstantSearch](https://github.com/algolia/instantsearch), [TanStack Table](https://github.com/TanStack/table), [PDF.js](https://github.com/mozilla/pdf.js), [DOMPurify](https://github.com/cure53/DOMPurify) | MIT; Apache-2.0; MIT; MIT; Apache-2.0; MPL-2.0 or Apache-2.0 | Facets, a grid that pages on the server, previews |
| HTML cleaning on the server | [nh3](https://github.com/messense/nh3) | MIT | [Bleach is unmaintained](https://raw.githubusercontent.com/mozilla/bleach/main/README.rst) since June 2026 |
| Previews | [Gotenberg](https://github.com/gotenberg/gotenberg), **with no network access** | MIT | Office or HTML to PDF. It had [SSRF advisories in 2026](https://advisories.gitlab.com/golang/github.com/gotenberg/gotenberg/v8/CVE-2026-42595/). |
| Login | [Keycloak](https://github.com/keycloak/keycloak) (or authentik) | Apache-2.0 | OIDC/SAML, Active Directory, multi-factor login |
| Fine-grained permissions (later) | [OpenFGA](https://github.com/openfga/openfga) or Cerbos | Apache-2.0 | When permissions become per-case or per-custodian |

### 5.3 Why this stack

- **Python** has the best PST, MSG, cryptography and machine-learning libraries, so workers and enrichment share one language.
- **OpenSearch** is the one engine that combines all of these for free under Apache-2.0:
  - boolean, phrase and proximity search
  - facets (aggregations)
  - deep paging with [search_after/PIT](https://docs.opensearch.org/latest/search-plugins/searching-data/paginate/); plain from+size stops at 10,000 hits
  - vector and hybrid search
  - document-level security, field masking, audit logs and OIDC
- **Licences:** most parts are permissive. The exceptions are manageable:
  - LGPL libraries (pypff, RTFDE, tnefparse) are imported unmodified, which is fine.
  - GPL tools (readpst, ClamAV) run as separate processes.
  - extract-msg (GPL-3.0) should run as a subprocess if the worker might ever be distributed.
  - Internal use alone triggers no GPL or LGPL obligation.
  - AGPL services (Garage, Datashare) matter only if users reach *modified* versions over the network.
- **Replaceable parts:** each part can be swapped later, for example the queue, the blob store or the login system.
- **Fit with the current system:** we do not know your current web interface. This pipeline can **feed** it (through the API or the OpenSearch index) or **replace** it.

### 5.4 What to store for each item (canonical record)

- **Identity and provenance:**
  - item ID, SHA-256 of the source file, custodian, case
  - internal node ID and folder path
  - provenance: allocated, orphan, recovered or repaired
  - parser name and version, pipeline version
- **Type:** message class and item type (mail, appointment, contact, task, note).
- **People:** sender (display name, SMTP address, X500 address); recipients split into To, Cc and Bcc with SMTP addresses.
- **Dates:** sent, received, created and modified, in UTC.
- **Content:**
  - subject and normalised subject
  - HTML body, text body, and which source the body came from
  - quote-stripped "new text"
  - language
- **Outlook fields:**
  - categories ([PidNameKeywords](https://docs.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxprops/18d20619-a886-4b14-b171-c06a22e7471b)), importance, sensitivity, flags, read state
  - [conversation index](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxomsg/9e994fbb-b839-495f-84e3-2c8c02c7dd9b) and topic
  - Internet Message-ID, In-Reply-To and References
  - transport headers
- **Attachments:**
  - name, size, true type, SHA-256
  - attach method (by value, embedded, OLE, reference, web)
  - extracted text, virus status, encrypted flag
- **Crypto status:** decrypted, signed-valid, signed-unverifiable or protected-unresolved, plus the key ID used.
- **Duplicates and threads:**
  - [EDRM MIH](https://edrm.net/edrm-projects/dupeid/), which is the MD5 of the Message-ID ([Relativity](https://help.relativity.com/RelativityOne/Content/Relativity/Processing/Processing_duplication_workflow_EDRM.htm))
  - content hash, duplicate_of, near-duplicate group
  - thread ID, inclusive flag
- **Enrichment:** entities, personal-data types, rule tags, ML category with confidence, topic, LLM labels with the model version.
- **Raw:** the full MAPI property bag as JSON, so nothing is lost.

### 5.5 Worker rules for reliability

- **Check the file type of every upload.** Use Magika and route each file to the right parser. Old office archives also hold OLM, MBOX, EML, DBX, NSF and NK2 files. Reject or queue formats you do not support.
  - A PST or OST found inside a ZIP or an email attachment goes back to intake as a new source, with a link to its parent.
  - Set limits against "decompression bombs": expansion ratio (for example 100:1), nesting depth (about 10) and total extracted bytes per item.
- **Stage the PST on local NVMe before parsing.** PST readers jump around the file at random offsets.
  - Stage only if free space is at least 1.2 × the total size of the files being processed at once.
  - Re-hash the staged copy and compare it with the intake SHA-256 before parsing.
- **Use one long-lived worker process per PST**, not one task per folder.
  - Opening a 30–80 GB file rebuilds libpff's index trees each time, so do not re-open it for every folder.
  - Save a checkpoint per folder (node ID) in Postgres, so a crash resumes where it stopped.
  - Set a timeout per GB, measured in Phase 0.
- **Isolate the native parser.** Run it in a subprocess with time and memory limits.
- **Configure the queue so crashes are not lost or looped.** With Celery's defaults, a task is acknowledged when it is received, so a crashed or long task is lost. Set:
  - `task_acks_late=True` and `task_reject_on_worker_lost=True` ([Celery configuration](https://docs.celeryq.dev/en/stable/userguide/configuration.html)), so a task whose worker dies is sent again
  - a broker `visibility_timeout` longer than your longest task ([Celery Redis broker](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html))
  - a retry counter in Postgres: after N failures, move the file to a "poison" state with an error row. Otherwise one PST that keeps crashing the parser is redelivered forever.
  - Or use Procrastinate, which keeps job state in Postgres.
- **Reconcile every PST.** Store expected, emitted and failed counts per folder, as Datashare does. **Never drop an item silently.** A failed item gets an error row.
- **Recover deleted items in a separate step.** Run `pffexport -m recovered` (built from main, because of the #174 file-name fix) as a subprocess. pypff alone gives only orphan items. Label the output provenance = recovered or orphan.
- **Very large or damaged files.** For ANSI files of 1.9 GB or more, check for truncation. Files that no parser handles go to the Windows lane, where Outlook can split them by date range. Record which split came from which original. `readpst -j` runs jobs in parallel for the cross-check.
- **Make results repeatable.** Store the parser version on each item, so a re-run with a newer parser can be compared.

### 5.6 Alternative stack: fork Open Archiver (TypeScript)

This is the faster start if your team is stronger in TypeScript. You get PST, mbox and EML intake, a user interface, BullMQ workers, Postgres, Tika and Meilisearch.

**What you would change:**
1. **Replace its PST step** (pst-extractor) with a libpff worker, so that "high"-encrypted, password-protected and large files work. Then test Cc/Bcc fidelity on your own files.
2. **Add tus uploads and the drop folder.**
3. **Swap Meilisearch for OpenSearch** if you need boolean queries, more than 1,000 hits, or full indexing of long texts. Meilisearch indexes up to 65,535 words per field.
4. **Build or buy** the audit log, legal hold, retention and SSO, which are Enterprise-only upstream.
5. **Add a classification worker.**

**Licence:** a modified AGPL program that staff use over a network must offer them its source code. That is usually acceptable for internal use.

**A Java-friendly variant:** run Datashare in server mode behind your intake service. The intake service splits each PST with `readpst -e -D -8`, as Datashare's docs suggest. Your own classification then writes results back as tags.

**Fidelity cost of both alternatives.** Both are built on EML. Open Archiver ingests and stores EML, so even a libpff worker would have to produce EML for it. Both therefore lose the data listed in 3.4: folder identity, categories, flags, conversation index, calendar recurrence, exact recipient types and recovered-item provenance. To get it back, add:
- a side table holding each message's MAPI properties and provenance, keyed by item hash
- user-interface filters fed from that side table

### 5.7 Starting hardware

This is a **rough estimate, not measured**. It is based on OpenSearch's advice to give the heap about [half of the RAM](https://docs.opensearch.org/latest/install-and-configure/install-opensearch/index/) and AWS's sizing rule: storage ≈ source × (1 + replicas) × 1.45 ([AWS](https://docs.aws.amazon.com/opensearch-service/latest/developerguide/bp-storage.html)).

- **One server:** 16 vCPU, 64 GB RAM, and 2 TB NVMe for the index and scratch space.
- **A NAS** of about 2–3 times the raw PST volume.
- **Optional:** one 24–48 GB GPU for the machine-learning and LLM layers.

Check these numbers in Phase 0.

---

## 6. Processing and classification pipeline

### 6.1 Stages

| Stage | What runs | What it produces | Becomes in the UI |
|---|---|---|---|
| **0. Upload and triage** | Hashing; header reader (pffinfo or your own code) | Source SHA-256, file kind, version, encryption type, password flag, size, custodian, case | Facets: source file, custodian, file kind, "had password", processing status |
| **1. Parse and normalise** | pypff, compressed_rtf, RTFDE, tnefparse | Folder, message class, dates, sender and recipients (SMTP), subject, bodies, Outlook categories, importance, sensitivity, flags, Message-ID, attachments, provenance | Facets: folder, item type, sender, recipient, categories, importance, sensitivity, has attachments, recovered. **Sort:** date, sender, subject, size. |
| **2. Crypto** | Section 2.3 tools | Crypto status, key ID, signature validity | Facets: encrypted, signed, decrypted, unresolved |
| **3. L1: deterministic** (CPU only, cheap) | **Threads:** [JWZ](https://www.jwz.org/doc/threading.html) / [RFC 5256](https://www.rfc-editor.org/rfc/rfc5256), plus the conversation index GUID as fallback<br>**Duplicates:** exact (MIH plus content hash) and near ([datasketch](https://github.com/ekzhu/datasketch) MinHash)<br>**Domains:** [tldextract](https://github.com/john-kurkowski/tldextract)<br>**Automated mail:** [RFC 3834](https://www.rfc-editor.org/rfc/rfc3834) Auto-Submitted, [RFC 2369](https://www.rfc-editor.org/rfc/rfc2369) List-* headers<br>**True file type:** [Magika](https://github.com/google/magika)<br>**Language:** [lingua-py](https://github.com/pemistahl/lingua-py) or [GlotLID](https://github.com/cisnlp/GlotLID)<br>**Quote and signature stripping:** [talon](https://github.com/mailgun/talon), [mail-parser-reply](https://github.com/alfonsrv/mail-parser-reply) | Thread ID, thread size, inclusive flag, duplicate and near-duplicate groups, sender and recipient domains, internal / external / mixed, direction, automated or newsletter, true attachment type and extension mismatch, language, "new text" | Facets: thread, duplicate group, domain, internal/external, direction, automated, attachment type, language. **Sort:** thread size. Cleaner input for every later step. |
| **4. L2: rules and personal data** | [OpenSearch percolator](https://docs.opensearch.org/3.8/query-dsl/specialized/percolate/) rules (Paperless-style: any, all, exact, regex, fuzzy); ePADD-style word lists; [Presidio](https://presidio.dataprivacystack.org/supported_entities/) with your country's ID formats; [GLiNER](https://github.com/urchade/GLiNER) for custom entities | Rule tags, word-list hits, personal-data types and counts, custom entities (contract numbers, project codes) | Facets: rule tags, personal-data types. **Sort/filter:** review priority |
| **5. L3: local ML** | [spaCy](https://spacy.io/usage/facts-figures) NER; embeddings ([bge-m3](https://huggingface.co/BAAI/bge-m3) MIT, or [Qwen3-Embedding](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) Apache-2.0) served by [TEI](https://github.com/huggingface/text-embeddings-inference); [BERTopic](https://github.com/MaartenGr/BERTopic) topics; categories from [SetFit](https://github.com/huggingface/setfit) or scikit-learn, trained on labels collected in [Label Studio](https://github.com/HumanSignal/label-studio) | People, organisations, places, amounts; topic; category with confidence; vectors | Facets: entities, topic, category. Filter on confidence. "Find similar"; hybrid search |
| **6. L4: optional local LLM** | [vLLM](https://github.com/vllm-project/vllm) with [JSON-schema output](https://docs.vllm.ai/en/latest/features/structured_outputs.html) and an Apache-2.0 model ([Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B), [Gemma 4](https://huggingface.co/google/gemma-4-E4B-it), [gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b)). Run it **only** on inclusive, de-duplicated threads and on items where the ML confidence is low. | Suggested categories, short summary, "possible privileged" flag, confidence | Facet: LLM category. Summary shown in the reading pane. Questions and answers with links to source messages. |
| **7. Index** | Bulk indexing into OpenSearch | All fields above | — |

### 6.2 Rules that keep labels trustworthy

- **Keep human labels and machine labels in separate fields.** A human decision always wins.
- **Store the pipeline, model and rule version** with every machine label, so you can re-run a layer cheaply.
- **Use the users' own Outlook categories** as free starting training labels.
- **Measure before you trust a model.** Build a small labelled test set from your own data, or use the public [Enron data](https://www.cs.cmu.edu/~enron/) for early prototypes.
- **Start categories without labels, then improve.** Begin with zero-shot classifiers ([GLiClass](https://github.com/Knowledgator/GLiClass), or the [DeBERTa "-c" models](https://huggingface.co/MoritzLaurer/deberta-v3-large-zeroshot-v2.0-c), which use commercially usable training data). Move to SetFit once analysts have labelled 10–50 examples per category.
- **Watch model licences.** [jina-embeddings-v3](https://huggingface.co/jinaai/jina-embeddings-v3) is CC-BY-NC (non-commercial). The [Marker](https://github.com/datalab-to/marker) model weights limit commercial use above a revenue threshold. The fastText lid.176 model is CC BY-SA, and the fastText repository is archived.

### 6.3 Speed and cost notes

All numbers here are rough, taken from the cited sources or derived from them.

- **Magika:** about 5 ms per file on one CPU (vendor figure).
- **spaCy NER:** `en_core_web_lg` handles about 10,000 words per second on a CPU. For 1 million quote-stripped emails of about 200 words, that is roughly 5.6 CPU-hours (derived).
- **Static embeddings:** 100–400 times faster on a CPU, keeping 85% or more of benchmark quality ([Hugging Face](https://huggingface.co/blog/static-embeddings)). This is the CPU-only path.
- **LLM on your own GPU:** [MLPerf v5.1 results from Red Hat](https://www.redhat.com/de/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results) show Llama-3.1-8B FP8 at about 5,777 tokens per second on one H100 and 1,642 on one L40S. The samples averaged 778 input and 73 output tokens. That suggests **about 3.5 hours (H100) or about 12 hours (L40S) per million short emails**. This is derived, assumes the speed counts output tokens, and long threads take longer.
- **vLLM versus Ollama:** in Red Hat's A100 test, vLLM reached 793 tokens per second under load and Ollama 41 ([Red Hat](https://developers.redhat.com/articles/2025/08/08/ollama-vs-vllm-deep-dive-performance-benchmarking)). Use vLLM for bulk work and Ollama only for small tests.
- **Hosted APIs** are cheap but **send data outside**. For example, Anthropic's batch price for Claude Haiku 5.5 is $0.05 per million input tokens and $0.25 per million output tokens. That is about $57 per million short emails (derived). But [batch processing is "Not eligible" for zero data retention](https://platform.claude.com/docs/en/build-with-claude/batch-processing): data is stored for up to 29 days. **Keep hosted AI off by default.**

---

## 7. What makes the UI "handy": feature checklist

**Search**
- [ ] One search box with AND/OR/NOT, "exact phrase", proximity, wildcard and fuzzy matching.
- [ ] Field search, such as `from:`, `to:`, `cc:`, `subject:`, attachment name, folder and `has:attachment`.
- [ ] Search inside attachment text and OCR text, and show where the match is.
- [ ] Highlighted snippets in the results.
- [ ] Batch search: paste a list of terms and get hit counts per term (as in Datashare).
- [ ] Analysers that understand your languages, and an email-address tokenizer (`uax_url_email`).
- [ ] Later: "find similar" and meaning-based search.

**Filters (facets with counts)**
- [ ] Source PST or custodian, folder path, item type, date histogram.
- [ ] Sender, sender domain, recipient, internal or external, direction.
- [ ] Outlook categories, importance, sensitivity, has attachments, attachment type.
- [ ] Language, automated or newsletter, thread, duplicate group.
- [ ] Crypto status, recovered items, OCR used, extraction errors.
- [ ] Tags, review status, rule tags, personal-data types, entities, topic, category and confidence.

**Sort and results grid**
- [ ] Sort by date, relevance, sender, subject, size, attachment count, thread size, review priority or confidence.
- [ ] Sorting and paging happen on the server with cursors (search_after), so millions of rows work. The AG Grid server-side row model is [paid](https://www.ag-grid.com/react-data-grid/row-models/); use TanStack Table.
- [ ] Choice of columns, keyboard navigation, and multi-select for bulk tagging and export.

**Reading pane and thread view**
- [ ] Full header with To, Cc and Bcc, source PST, folder and custodian.
- [ ] Badges: recovered, decrypted, signed, encrypted-unresolved, duplicate, OCR.
- [ ] An "expert" tab with raw headers and MAPI properties.
- [ ] Thread tree (JWZ plus conversation index) with quoted text collapsed, inclusive emails marked, and gaps for missing messages shown.

**Attachments**
- [ ] List with true type, size, hash and virus status.
- [ ] Image thumbnails, PDF.js preview, and Office files shown as PDF through Gotenberg.
- [ ] Embedded emails open in place.
- [ ] Original download is audited.

**Other item types**
- [ ] Calendar, contacts and tasks shown as proper views, with recurrence decoded. bod09/pst-viewer is a good reference.

**Tagging and review**
- [ ] Manual and bulk tags, stars and notes.
- [ ] "Accept or reject suggested category" buttons, which feed training.
- [ ] Review status.

**Saved searches**
- [ ] Save searches and share them with the team.
- [ ] Alert when new uploads match a saved search (percolator).

**Export**
- [ ] EML, rendered PDF, and CSV of metadata.
- [ ] ZIP with a hash manifest.
- [ ] Optional MSG through [MsgKit](https://github.com/Sicos1977/MsgKit).
- [ ] Every export is audited.
- [ ] **Only if the tool supports legal or HR cases** (decide in Phase 0): a legal-review export (Concordance DAT with an Opticon OPT image cross-reference, or EDRM XML) with Bates numbering, a privilege-log CSV and a hash manifest. This is a v2 item.

**Dashboards**
- [ ] Volume over time, top senders and domains, categories, personal-data heat map.
- [ ] Processing status per PST (expected / emitted / failed).
- [ ] Later: communication graph ([sigma.js](https://github.com/jacomyal/sigma.js)) and topic map ([Embedding Atlas](https://github.com/apple/embedding-atlas)).

**Processing page**
- [ ] Per-upload progress and per-item errors.
- [ ] Re-run with a newer parser.

**Accessibility**
- [ ] Keyboard use, screen-reader labels, and translated interface text for staff who are not native speakers.

**Safe HTML rendering (required)**
- [ ] Clean the HTML on the server (nh3) **and** in the browser (DOMPurify).
- [ ] Show it in a sandboxed iframe. **Never combine `allow-scripts` with `allow-same-origin`**: [MDN](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe) warns that this defeats the sandbox.
- [ ] Use a strict [Content Security Policy](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy): `default-src 'none'`, no scripts, and images only from your own attachment endpoint.
- [ ] Rewrite `cid:` links ([RFC 2392](https://www.rfc-editor.org/rfc/rfc2392)) to authenticated attachment URLs.
- [ ] Block remote images and fonts by default, to stop tracking pixels and data leaks. If you allow loading them, log it.
- [ ] Show the real URL of each link, open it with `rel="noopener noreferrer"`, and warn when the visible text and the target differ.
- [ ] Provide a plain-text fallback. Convert RTF to HTML first, then clean it.

---

## 8. Security, privacy and compliance checklist

**Access**
- [ ] Single sign-on through OIDC (Keycloak) with multi-factor login. No shared accounts.
- [ ] Roles: admin, uploader, reviewer and viewer.
- [ ] Per-case or per-custodian visibility, enforced in the API **and** backed by OpenSearch document-level security. Mask personal-data fields where needed.

**Evidence handling**
- [ ] Fill in an acquisition form for every file: custodian, source machine and path, collector, date, and authorisation ID. Keep it with the file record.
- [ ] Hash every file **at the source** before upload (for example with PowerShell `Get-FileHash`), and again on arrival (SHA-256). Reject any mismatch. A browser or SMB upload can change or cut off a file without anyone noticing.
- [ ] Store the hashes separately. This is [NIST IR 8387](https://nvlpubs.nist.gov/nistpubs/ir/2022/NIST.IR.8387.pdf) best practice.
- [ ] Keep a write-once copy of every original.
- [ ] Never open originals in Outlook or run SCANPST on them. Work on copies, and label any repaired output.
- [ ] Encrypt data at rest (disk or volume encryption) and use TLS everywhere.
- [ ] Back up the database, blobs and index snapshots, and test restores.

**Untrusted files**
- [ ] Run parsers in containers with:
  - no network
  - a read-only file system
  - a non-root user
  - CPU, memory and time limits
- [ ] Keep libpff current. Out-of-bounds read bugs were fixed in October 2026 ([#172](https://github.com/libyal/libpff/issues/172)).
- [ ] Scan every extracted attachment with ClamAV. Do not preview infected files.
- [ ] Run Gotenberg, LibreOffice and Tika with **no internet access**.

**Web application**
- [ ] Safe HTML rendering (Section 7).
- [ ] CSRF protection, rate limits, and upload quotas (tusd pre-create hook).
- [ ] Never expose OpenSearch, Valkey, Postgres or admin consoles to the user network. Hoover's admin site, for example, logs every visitor in as "root" by design ([README](https://raw.githubusercontent.com/liquidinvestigations/hoover-snoop2/master/Readme.md)).
- [ ] Remove unmaintained parts: Bleach, MinIO Community Edition, and the [Arq](https://raw.githubusercontent.com/python-arq/arq/main/README.md) queue, which is in maintenance-only mode.

**Keys and decryption**
- [ ] Keep S/MIME keys and passwords in a secrets vault, with named custodians and every use logged.
- [ ] Use pyca/cryptography 50.0.0 or later.
- [ ] Give any RMS super-user account narrow scope and keep it logged. Note that Microsoft's logs [do not flag the user as a super user](https://learn.microsoft.com/en-us/purview/encryption-super-users).
- [ ] Give decrypted S/MIME and IRM text its **own access tier**. By default, only the authorised decryptor and the case owner can see it. Enforce this with OpenSearch document-level security.

**Audit**
- [ ] Keep an append-only log of logins, searches, item views, downloads, exports, tag changes and decryptions: who, what and when.
- [ ] Turn on OpenSearch audit logs.

**Compliance**
- [ ] Legal basis, data-protection impact assessment and scope for each case (Section 2.5).
- [ ] Where national law requires it, consult the works council or union before processing staff mailboxes.
- [ ] Rules for privileged, HR and personal mail.
- [ ] Before deleting or de-duplicating any original, check whether a litigation or regulatory hold applies.
- [ ] A retention period for each kind of data: originals, extracted text, indexes and decryption keys.
- [ ] Deletion you can prove: encrypt each case with its own key, and delete the key at the end ("crypto-shredding"). This also covers snapshots and backups.
- [ ] A process for data-subject requests.

**AI, telemetry and outbound traffic**
- [ ] No hosted AI by default.
- [ ] Block outbound internet traffic for the whole stack by default. Add a Phase 0 test that checks the stack makes no outbound connections.
- [ ] Mirror ClamAV virus-definition updates (freshclam) on a local server.
- [ ] Turn off telemetry:
  - [Unstructured](https://github.com/Unstructured-IO/unstructured): `DO_NOT_TRACK=true`
  - Next.js: `NEXT_TELEMETRY_DISABLED=1`
  - Meilisearch (if used): `MEILI_NO_ANALYTICS=true`
  - Hugging Face models: `HF_HUB_OFFLINE=1` and `HF_HUB_DISABLE_TELEMETRY=1`, with model weights downloaded in advance
  - vLLM: `VLLM_NO_USAGE_STATS=1` or `DO_NOT_TRACK=1`
- [ ] Pin an offline copy of tldextract's public suffix list.

**Operations**
- [ ] Monitoring with Prometheus and Grafana: queue depth, items per second, error rate, and OpenSearch heap and disk.
- [ ] Build pffexport from a pinned main-branch commit in CI, with a software bill of materials (SBOM).
- [ ] Before upgrading OpenSearch, test re-indexing and restoring a snapshot.
- [ ] A runbook for re-processing with a new parser version, including a report of differences against the stored parser version.

**Licences**
- [ ] Record the obligations of AGPL, GPL, LGPL and RPL components (Sections 3 and 4), and get legal review.

---

## 9. Phased plan

**About the time estimates in this section:** they are rough guesses for two experienced developers. They come from the number of components and from the architecture researcher's estimate. Nothing was measured. Phase 0 results should replace them.

### Phase 0: Proof of concept and parser bake-off (rough: 2–4 weeks)

**Entry criteria (authorisation first)**
- **The header-only survey** (step 1) reads no mail content. It can run under IT's existing admin mandate.
- **Everything that reads content** (steps 2 to 7) needs a signed scope and a data-protection impact assessment (DPIA) screening **before** it starts.
- Run the user-interface trial on public data (EDO Enron PSTs) or on PSTs whose owners have agreed.

**Scope**
1. **Survey every file.** Record:
   - count, size, PST or OST, header version
   - encryption type and password flag
   - counts by (wVer, bCryptMethod), to size the WIP and Windows-lane problem
   - largest file and damaged files

   pffinfo prints most of these.
2. **Pick a sample, and build a "golden" test set:**
   - **From your files:** at least 30 files, chosen across file kinds, size bands and custodians. Include every file over 8 GB, known-damaged files and some OSTs.
   - **Public files:** [dfirlabs/pst-specimens](https://github.com/dfirlabs/pst-specimens) and the [EDO Enron PST set](https://enrondata.readthedocs.io/en/latest/data/edo-enron-email-pst-dataset/), for repeatable and scale tests. Check the Enron set's licence. It contains real personal data, so handle it as sensitive.
   - **Hard cases the public sets lack.** Create them yourself with Outlook on an isolated test machine:
     - PSTs with a password, compressible and high encryption, and both Unicode and ANSI formats
     - Cyrillic or CJK mail, RTF-only bodies, recurring meetings with exceptions, and contacts with photos
     - S/MIME signed and encrypted mail (RSA with AES, and 3DES), using a throwaway test certificate authority
     - IRM-protected mail from a Microsoft 365 test tenant
     - files over 8.6 GB (the #170 sizes), plus cut-off and corrupted copies
   - Write the expected values in a manifest, and re-run the set in CI on every libpff upgrade.
3. **Run the parsers:**
   - pypff 20261030, plus pffexport built from main
   - `readpst -D -e`
   - Microsoft outlook-pst, on healthy PSTs only, as a reference
   - optionally XstReader, if you are a .NET team
   - optionally ys-outlook-parser as a lab reference only, because of its licence
   - an Aspose trial only if gaps remain
4. **Compare against an independent reference.** libpff and readpst can share blind spots (hidden items, search folders), so their agreement alone proves little. **Write the decision rule down before you run the tests.**
   - **Expected counts:** on a Windows desk, use [MFCMAPI](https://github.com/microsoft/mfcmapi) to read each sample folder's PidTagContentCount and PidTagAssociatedContentCount.
   - **Match items across parsers:** by node ID, then PidTagSearchKey, then the MD5 of the Message-ID.
   - **Compare per item:**
     - sender SMTP address versus X500 address
     - To, Cc and Bcc counts
     - SHA-256 of the normalised body, for HTML and RTF-only bodies
     - attachment counts, names and SHA-256 hashes, including embedded emails
     - appointment start, end and recurrence
     - contacts
     - codepage-decoded subject
     - recovered items
   - **Score each parser:** a pass/fail matrix, GB per hour, peak memory and crash count.
5. **Count protected content:** S/MIME (including legacy `IPM.Note.Secure` classes), IRM (`message.rpmsg`), PGP and encrypted attachments.
6. **Run a user-interface trial.** On an isolated machine, load public or consented PSTs into Datashare and Open Archiver. Ask 3–5 users to do real tasks, and write down their must-haves.
7. **Build a cost model** for a 3-year comparison:
   - hardware: server, NAS and optional GPU, from price quotes
   - storage: bytes of blobs, index and vectors per GB of PST, measured on the sample, then multiplied by the corpus size and by backups
   - staff time for building and upkeep (for example 0.5 FTE per year as a starting assumption)
   - compared with Microsoft 365 (licence or add-on × custodians × months) and with quotes for Intella, Aid4Mail and MailStore
8. **Decide** on licences, build versus buy, hosting, the team's technology stack, and whether a legal-review export is needed.

**Exit criteria**
- A written corpus profile: counts by kind, size, (wVer, bCryptMethod) and encryption.
- On the sample, every item is either parsed or listed with a reason. Per-folder counts match MFCMAPI's reference counts, or every difference is explained.
- Speed and memory per GB measured on your own hardware.
- The golden test set and its manifest are in CI.
- Signed decisions on: parser, search engine, licences, and build or buy, backed by the cost model.

### MVP (rough: 2–4 months)

**Scope**
- **Intake:** Uppy and tusd upload plus the drop folder, hashing, triage, and quarantine of WIP and unknown files.
- **Parsing:** sandboxed pypff workers (one long-lived process per PST, with folder checkpoints), reconciliation reports, readpst as fallback, and a retry cap with a "poison" state.
- **Normalised model:** bodies (HTML, RTF-to-HTML, codepage-aware text), attachments stored by hash, Tika text and ClamAV.
- **L1 enrichment:**
  - threads and exact duplicates
  - domains and internal/external
  - item type
  - Outlook categories, importance and sensitivity
  - automated mail and language
- **Search and user interface:**
  - OpenSearch index
  - search, facets, sort, and a grid with cursor paging
  - safe reading pane
  - attachment download with PDF and image preview
  - manual tags and saved searches
  - EML and CSV export
- **Security:** Keycloak login, per-case and per-custodian roles, and the audit log.
- **Detection and flagging** of S/MIME, IRM and encrypted attachments. No decryption yet.

**Exit criteria**
- Pilot users find a list of known emails they prepared in advance.
- Every processed PST has a reconciliation report with **zero unexplained missing items**.
- Re-processing a PST gives the same result.
- A security review of sandboxing, HTML rendering, access control and the audit log has passed.

### v2 (rough: plus 2–3 months)

**Scope**
- **Rules and personal data:** rules engine (percolator) and word lists, Presidio, spaCy and GLiNER entities.
- **Better text:** quote and signature stripping, near-duplicates, the inclusive-email flag.
- **Display:** OCR, Gotenberg previews, thread view, calendar, contact and task views with recurrence decoded.
- **Recovered items:** the `pffexport -m recovered` pass, labelled by provenance.
- **Windows MAPI lane** for quarantined wVer 37 and unreadable files.
- **Legal-review export** (Concordance/EDRM, Bates numbers, privilege log), if Phase 0 decided it is needed.
- **Decryption:** S/MIME with authorised keys; Office and PDF files with authorised passwords.
- **Reporting:** dashboards, batch search, PDF export.

**Exit criteria**
- Rule and personal-data precision and recall checked on a labelled sample, and accepted by users.
- Every decryption is visible in the audit log.

### v3 (rough: plus 3 months or more)

**Scope**
- **Meaning-based search:** embeddings and hybrid search, BERTopic topics.
- **Learned categories:** office categories trained with SetFit or scikit-learn from Label Studio labels, with active learning.
- **Optional local LLM** through vLLM: summaries, suggested categories, and questions and answers with links to source messages.
- **Analysis views:** communication graph and topic map.
- **IRM:** a MIP SDK sidecar or the Purview route.
- **Scale and permissions:** OpenFGA permissions, legal hold and retention jobs, scale-out.

**Exit criteria**
- Categories meet accuracy targets agreed with users on a held-out labelled set.
- LLM outputs are spot-checked.
- Speed and cost fit the budget.

---

## 10. Build versus buy, risks and open questions

### 10.1 Options compared

| Option | What you get | Licence / cost | Wins when | Weak when |
|---|---|---|---|---|
| **Build (recommended stack)** | Exactly your categories, filters and user interface; data stays on-premises | Open source; staff time | PSTs have no owner or are shared; data must stay on-premises; custom classification is the goal | Small team, no time for upkeep |
| Deploy Datashare as is | Investigation search, NER, roles, thread view | AGPL; no fee | Mainly searching a fixed set of PSTs | No upload; no content classification; no "high"-mode PSTs without readpst first. **Fidelity cost:** EML-level only (see 5.6). |
| Fork Open Archiver | Email-style archive interface quickly | AGPL core; Enterprise is paid | TypeScript team, archive-style use | Weak PST parser; compliance features are paid. **Fidelity cost:** EML-level only, unless you add a MAPI side table (see 5.6). |
| **Microsoft 365 PST Import + Purview eDiscovery** | Standard (E3-class): search, holds, export, cases. Premium: review sets, OCR, threading, decryption of Microsoft-encrypted mail, tagging, near-duplicates, themes ([Microsoft](https://learn.microsoft.com/en-us/purview/edisc)) | Network upload is free. Needs Exchange Online licences. Premium needs E5, or E3 plus an E5 Compliance / eDiscovery add-on for each custodian; add that cost to the comparison. | PSTs map to licensed or former users; E5 already owned; cloud allowed; **IRM mail present** | Orphan or shared PSTs; sovereignty rules; custom classification |
| [Aspose.Email](https://products.aspose.com/email/) | Commercial PST/OST library | Paid per developer or site | Open-source parsers fail on part of your files; you must write PSTs | Cost; still a library, not an application |
| [Intella Connect](https://www.vound-software.com/connect) (Vound) | Web review platform: threading, near-duplicates, social graph. Tiers: 4 cases / 10 users, or "Connect 25": 25 cases / 60 users | Commercial | You need eDiscovery-grade review now | Cost; closed |
| [Nuix](https://www.nuix.com/resources/decrypting-email-and-documents-office-365) | Processing and review; RMS decryption through tenant authorisation | Commercial | Large legal matters | Cost |
| [Aid4Mail](https://www.aid4mail.com/) | Conversion and processing, deleted-mail recovery, MIH de-duplication, AI classification | Commercial | One-off processing or conversion work | Not a shared web search tool |
| [MailStore Server](https://www.mailstore.com/en/products/mailstore-server/) | On-premises Windows archive with web access and PST import | Commercial (price not verified) | Simple archive, low effort | Windows only; little custom classification |

### 10.2 Microsoft 365 route: key limits

- **Upload:** network upload is free, and **AzCopy is the only supported upload method** ([Microsoft](https://learn.microsoft.com/en-us/purview/use-network-upload-to-import-pst-files)). ANSI and Unicode PSTs from Outlook 2007 and later are accepted.
- **Size and speed:**
  - Up to 20 GB per PST is **recommended**. It is a performance advice, not a hard limit.
  - Import runs at about 24 GB per mailbox per day.
  - Items over 150 MB are skipped.
  - A mapping CSV can hold at most 500 rows, and this is enforced.
  - Up to 100 GB per archive import ([FAQ](https://learn.microsoft.com/en-us/purview/pst-import-faq)).
- **Storage:** uploaded PSTs are deleted 30 days after the last job.
- **Archive limits** ([limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits), [auto-expanding](https://learn.microsoft.com/en-us/purview/autoexpanding-archiving)):
  - 50 GB on Business Basic, Business Standard, E1 and Exchange Online Plan 1.
  - Auto-expanding up to 1.5 TB on Business Premium, E3 and Exchange Online Plan 2, growing by at most 1 GB per day.
  - Up to **3 TB** for E5, A5, G5 and Purview Suite mailboxes, rolling out since mid-October 2026.
  - An archive may hold the mail of **one user or one licensed entity**, such as a team's shared mailbox. **Do not import several people's PSTs into one archive.** A shared-mailbox archive above 50 GB needs an Exchange Online Plan 2 licence.
- **Former users:** a former user's PST can be imported into an *inactive* mailbox by giving its ExchangeGuid in the mapping CSV. This works only if that mailbox was on hold when the account was deleted.
- **Retention hold:** the import service turns on retention hold (RetentionHoldEnabled) for the mailbox with no end date. Plan when and how to release it.
- **Privacy:** imported mail becomes visible to the mailbox owner. Check this is acceptable before importing.
- **Decryption:** needs the RMS Decrypt role, and covers only your own tenant's Microsoft encryption, not on-premises AD RMS. The mailbox owner must have had access to the content. No S/MIME. Top-level items only.
- **Cost:** licences × custodians × months, plus E5 or the add-on for each custodian.

### 10.3 Risks

| Risk | Why it matters | Mitigation |
|---|---|---|
| Silent data loss | Parsers can skip items without error (libpff #170; readpst without `-D`) | Reconciliation counts, two parsers, per-item error rows |
| libpff is "alpha" or "pre-release" | Bugs are found in large files | Pin versions, test on your own corpus, keep readpst and Aspose as fallbacks |
| WIP (wVer 37) or unknown formats | Most parsers refuse them; libpff may misparse them silently (untested). If many recent PSTs are wVer 37, a large share stays unreadable. | Header triage and quarantine; count them in Phase 0; Windows MAPI lane (Section 2.4) |
| IRM mail unreadable | Needs the tenant, or the old on-premises AD RMS server | Flag it; use the Purview route for tenant mail; ask early whether the tenant and any AD RMS cluster key still exist |
| S/MIME keys lost | Content cannot be read | Index metadata only; check AD Certificate Services key archive |
| OSTs are partial | Missing older mail | Re-export live mailboxes from the server |
| Licence obligations | AGPL, GPL, RPL, LGPL | Separate processes, legal review, a licence register |
| Privacy and misuse | Sensitive personal data | Authorisation, roles, audit, data-protection impact assessment |
| Malicious content | Attachments and HTML can attack users | Sandboxing, ClamAV, safe rendering, no network for converters |
| Scale | Tens of GB per file, millions of items | Measure in Phase 0, split tasks, size OpenSearch |
| Dependency churn | MinIO, Bleach and Aleph changed status in 2025–26 | Prefer foundation-governed projects; review dependencies yearly |
| AI label errors | Wrong categories mislead users | Human review, confidence thresholds, separate human and machine labels |
| Upkeep of a custom build | The team must maintain it | Few, well-known parts; documentation; a budget for upkeep |

### 10.4 Open questions the team must answer

1. **The files:** how many, total GB, largest file? What is the mix of ANSI, Unicode and OST? Are any damaged? Are any WIP, S/MIME or IRM?
2. **The current web interface:** what does it do (technology, login, data)? Should the new pipeline feed it or replace it?
3. **Microsoft 365:** do the PSTs belong to current or former Microsoft 365 users? Which licences do you have (E3, E5)? Is cloud storage allowed?
4. **What "decrypt" means for you:**
   - Do you hold S/MIME keys (PFX files, or an AD Certificate Services key archive)?
   - Was IRM or Purview used? Does that tenant still exist? Can a super user be approved?
   - Was AD RMS ever deployed on-premises? Does its cluster key (TPD) still exist?
   - Was WIP ever deployed? Does a Data Recovery Agent certificate exist?
5. **Live mailboxes:** are any still on the server? If so, export them from there instead of using OSTs.
6. **Licence policy:** is LGPL acceptable? GPL tools as separate processes? AGPL? RPL?
7. **Access:** who may see what (per custodian, department or case)? Do you need legal hold, chain of custody and defensible export, or only internal search?
8. **Languages:** which languages and scripts appear in the mail? Which codepages did the old ANSI PSTs use? What share of attachments are scans?
9. **Categories:** which categories does the office need? Who will maintain rules and labels?
10. **Hardware:** is a GPU available? What is the server budget?
11. **Hosted AI:** is any hosted AI allowed? If yes, on which data?
12. **Team skills:** Python, TypeScript or .NET?
13. **PST output:** do you need to write or export PST files?
14. **Old addresses:** how will you map old Exchange X500 addresses to SMTP when the SMTP property is missing? Do old address-book exports exist?
15. **Other formats:** do the archives also hold OLM, MBOX, EML, DBX, NSF or NK2 files, or PSTs inside ZIP files?
16. **Legal holds:** do any litigation or regulatory holds apply to these files? Is a works-council or union consultation needed?
17. **Legal export:** will the tool be used for legal or HR cases that need a defensible export and a privilege log?

---

## 11. Sources

**Microsoft specifications and documentation (PST/OST formats)**
- [MS-PST overview](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/) · [HEADER (wVer, bCryptMethod)](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/c9876f5a-664b-46a3-9887-ba63f113abf5) · [Password §4.2](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/a1b4b061-398d-4252-8593-1e42c0908ac6) · [Encryption §4.1](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/798f15fa-2e4f-4597-9059-ffe7895cd7b8) · [Cyclic algorithm](https://learn.microsoft.com/en-us/openspecs/office_file_formats/ms-pst/9979fc01-0a3e-496f-900f-a6a867951f23)
- [libyal PFF format document (4K OST)](https://raw.githubusercontent.com/libyal/libpff/main/documentation/Personal%20Folder%20File%20(PFF)%20format.asciidoc)
- [MS-OXOSMIME](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxosmime/58b44f9e-af38-4068-b100-fcfc8fae91a1) · [MS-OXORMMS](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxormms/) · [MS-OXRTFEX](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxrtfex/4f09a809-9910-43f3-a67c-3506b09ca5ac) · [MS-OXRTFCP](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxrtfcp/) · [Recurrence pattern](https://learn.microsoft.com/en-us/office/client-developer/outlook/mapi/how-to-read-and-parse-a-recurrence-pattern) · [MS-OXCMSG codepage](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxcmsg/131c2a0f-7745-4f0c-ba39-ab6bde82626b)
- [PidTagAttachMethod](https://learn.microsoft.com/en-us/office/client-developer/outlook/mapi/pidtagattachmethod-canonical-property) · [Conversation index (MS-OXOMSG)](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxomsg/9e994fbb-b839-495f-84e3-2c8c02c7dd9b) · [PidTagSenderSmtpAddress](https://learn.microsoft.com/en-us/office/client-developer/outlook/mapi/pidtagsendersmtpaddress-canonical-property) · [PidNameKeywords](https://docs.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxprops/18d20619-a886-4b14-b171-c06a22e7471b)
- [PST/OST size limits](https://learn.microsoft.com/en-us/microsoft-365-apps/outlook/data-files/configure-size-limit-outlook-data-files) · [OST sync window](https://learn.microsoft.com/en-us/troubleshoot/outlook/user-interface/only-subset-items-synchronized) · [OST is a copy](https://support.microsoft.com/outlook/open-or-import-items-from-an-offline-outlook-data-file-ost) · [Cached mode not in new Outlook](https://support.microsoft.com/outlook/turn-on-cached-exchange-mode) · [New Outlook and PST](https://support.microsoft.com/outlook/open-and-find-items-in-an-outlook-data-file-pst) · [SCANPST](https://support.microsoft.com/office/repair-outlook-data-files-pst-and-ost-25663bc3-11ec-4412-86c4-60458afc5253) · [KB 257757: server-side automation](https://support.microsoft.com/kb/257757/en-us)

**PST readers**
- libpff: [repository](https://github.com/libyal/libpff) · [PyPI](https://pypi.org/project/libpff-python/) · [releases](https://github.com/libyal/libpff/releases) · [#170](https://github.com/libyal/libpff/issues/170) · [#172](https://github.com/libyal/libpff/issues/172) · [#174](https://github.com/libyal/libpff/issues/174) · [pffexport manual](https://raw.githubusercontent.com/libyal/libpff/main/manuals/pffexport.1) · [encryption code](https://raw.githubusercontent.com/libyal/libpff/main/libpff/libpff_encryption.c)
- libpst: [home](https://www.five-ten-sg.com/libpst/) · [readpst manual](https://www.five-ten-sg.com/libpst/rn01re01.html) · [mirror](https://github.com/pst-format/libpst) · [ChangeLog](https://raw.githubusercontent.com/pst-format/libpst/main/ChangeLog) · [readpst.c](https://raw.githubusercontent.com/pst-format/libpst/main/src/readpst.c)
- java-libpst: [repository](https://github.com/rjohnsondev/java-libpst) · [PSTFile.java](https://raw.githubusercontent.com/rjohnsondev/java-libpst/develop/src/main/java/com/pff/PSTFile.java) · [#97](https://github.com/rjohnsondev/java-libpst/issues/97)
- Apache Tika: [home](https://tika.apache.org/) · [LibPstParser](https://tika.apache.org/4.0.0/api/org/apache/tika/parser/microsoft/libpst/LibPstParser.html) · [pom (java-libpst version)](https://raw.githubusercontent.com/apache/tika/main/tika-parent/pom.xml)
- pst-extractor: [repository](https://github.com/epfromer/pst-extractor) · [#41](https://github.com/epfromer/pst-extractor/issues/41) · [PR #43](https://github.com/epfromer/pst-extractor/pull/43)
- Go and .NET readers: [go-pst](https://github.com/mooijtech/go-pst) · [go-pst #48](https://github.com/mooijtech/go-pst/issues/48) · [outlook-pst-go](https://github.com/grokify/outlook-pst-go) · [XstReader](https://github.com/iluvadev/XstReader) · [ParoIT.PSTFileFormat](https://github.com/paro-it-de/pstfileformat-ng)
- Rust readers: [Microsoft outlook-pst-rs](https://github.com/microsoft/outlook-pst-rs) · [header.rs](https://raw.githubusercontent.com/microsoft/outlook-pst-rs/main/crates/pst/src/ndb/header.rs) · [#38](https://github.com/microsoft/outlook-pst-rs/issues/38) · [outlook-pst-ost](https://crates.io/crates/outlook-pst-ost) · [ys-outlook-parser](https://github.com/Yamato-Security/ys-outlook-parser) · [RPL-1.5](https://opensource.org/license/rpl-1-5)
- Other: [pff-tools](https://github.com/avranju/pff-tools) · [libratom](https://github.com/libratom/libratom) · [artemis](https://github.com/puffycid/artemis) · [pst-specimens](https://github.com/dfirlabs/pst-specimens) · [MFCMAPI](https://github.com/microsoft/mfcmapi) · [Redemption](https://www.dimastr.com/redemption/home.htm) · [pstsdk](https://github.com/enrondata/pstsdk)
- Commercial readers: [Aspose password docs](https://docs.aspose.com/email/net/working-with-pst-password-protection/) · [Aspose OST docs](https://docs.aspose.com/email/python-net/read-and-convert-outlook-ost-files/) · [Aspose large PST](https://docs.aspose.com/email/net/working-with-large-pst-files/) · [Independentsoft PST .NET](https://www.independentsoft.de/pst/index.html)

**Body, MSG and TNEF helpers**
- [compressed_rtf](https://github.com/delimitry/compressed_rtf) · [RTFDE](https://github.com/seamustuohy/RTFDE) · [extract-msg](https://github.com/TeamMsgExtractor/msg-extractor) · [MSGReader](https://github.com/Sicos1977/MSGReader) · [MsgKit](https://github.com/Sicos1977/MsgKit) · [tnefparse](https://github.com/koodaamo/tnefparse)

**Decryption**
- OpenSSL: [cms](https://docs.openssl.org/3.0/man1/openssl-cms/) · [pkcs12](https://docs.openssl.org/3.0/man1/openssl-pkcs12/) · [legacy provider](https://docs.openssl.org/3.0/man7/OSSL_PROVIDER-legacy/)
- Python and .NET crypto libraries: [pyca/cryptography changelog](https://raw.githubusercontent.com/pyca/cryptography/main/CHANGELOG.rst) · [M2Crypto](https://pypi.org/project/M2Crypto/) · [asn1crypto](https://github.com/wbond/asn1crypto) · [MimeKit](https://github.com/jstedfast/MimeKit) · [enigma](https://github.com/McFlip/enigma)
- Microsoft rights management: [MIP SDK email](https://learn.microsoft.com/en-us/information-protection/develop/concept-email) · [MIP SDK releases](https://learn.microsoft.com/en-us/information-protection/develop/version-release-history) · [Purview eDiscovery decryption](https://learn.microsoft.com/en-us/purview/edisc-decryption) · [RMS super users](https://learn.microsoft.com/en-us/purview/encryption-super-users) · [Set-FileLabel](https://learn.microsoft.com/en-us/powershell/module/purviewinformationprotection/set-filelabel) · [bored-engineer/rms](https://github.com/bored-engineer/rms)
- Encrypted attachments: [msoffcrypto-tool](https://github.com/nolze/msoffcrypto-tool) · [pikepdf security](https://pikepdf.readthedocs.io/en/latest/topics/security.html) · [oletools](https://github.com/decalage2/oletools)
- PGP: [RFC 3156](https://www.rfc-editor.org/rfc/rfc3156) · [GpgOL message conversion](https://wiki.gnupg.org/GpgOL/MessageConversion?action=raw) · [python-gnupg](https://github.com/vsajip/python-gnupg)
- WIP and key recovery: [WIP deprecation](https://learn.microsoft.com/en-us/windows/win32/devnotes/windows-information-protection-api) · [WIP DRA certificate](https://learn.microsoft.com/pt-pt/windows/security/information-protection/windows-information-protection/create-and-verify-an-efs-dra-certificate) · [AD CS key recovery](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-server-2008-r2-and-2008/ee449478(v=ws.10))

**Platforms**
- Datashare: [repository](https://github.com/ICIJ/datashare) · [tuning](https://icij.gitbook.io/datashare/server-mode/indexing/tuning.md) · [scenarios](https://icij.gitbook.io/datashare/server-mode/indexing/scenarios.md) · [ResilientOutlookPSTParser](https://raw.githubusercontent.com/ICIJ/extract/master/extract-lib/src/main/java/org/icij/extract/parser/ResilientOutlookPSTParser.java)
- OpenAleph and Aleph: [OpenAleph](https://github.com/openaleph/openaleph) · [ingest-file PST](https://raw.githubusercontent.com/openaleph/ingest-file/main/ingestors/email/outlookpst.py) · [OpenAleph versions](https://darc.li/docs/openaleph/dev-admin-guide/103/versions/) · [Aleph README](https://raw.githubusercontent.com/alephdata/aleph/develop/README.rst) · [Aleph Pro FAQ](https://www.occrp.org/en/announcement/aleph-pro-frequently-asked-questions-on-the-future-of-occrps-investigative-data-platform/)
- Open Archiver: [repository](https://github.com/LogicLabs-OU/OpenArchiver) · [PST docs](https://docs.openarchiver.com/user-guides/email-providers/pst.html) · [docs](https://docs.openarchiver.com/) · [releases](https://github.com/LogicLabs-OU/OpenArchiver/releases)
- Investigation and forensics: [Hoover snoop2](https://github.com/liquidinvestigations/hoover-snoop2) · [Hoover4](https://github.com/liquidinvestigations/hoover4) · [FreeEed decision record](https://raw.githubusercontent.com/shmsoft/FreeEed/master/docs/decisions/processing-engine.md) · [ePADD](https://github.com/ePADD/epadd) · [IPED](https://github.com/sepinf-inc/IPED) · [IPED LibpffPSTParser](https://raw.githubusercontent.com/sepinf-inc/IPED/master/iped-parsers/iped-parsers-impl/src/main/java/iped/parsers/mail/LibpffPSTParser.java) · [Autopsy](https://github.com/sleuthkit/autopsy)
- Email archives and groupware: [Bichon](https://github.com/rustmailer/bichon) · [msgvault](https://github.com/kenn-io/msgvault) · [gromox](https://github.com/grommunio/gromox) · [mailpiler import](https://www.mailpiler.org/documentation/importing-emails) · [s1t5 mail-archiver](https://github.com/s1t5/mail-archiver)
- Other: [Paperless-ngx matching](https://raw.githubusercontent.com/paperless-ngx/paperless-ngx/main/docs/advanced_usage.md) · [Open Semantic Search](https://github.com/opensemanticsearch/open-semantic-search) · [bod09/pst-viewer](https://github.com/bod09/pst-viewer) · [Recoll](https://www.recoll.org/pages/features.html) · [Benno licences](https://www.benno-mailarchiv.de/en/source-code-licenses/) · [MailArchiva OSS](https://sourceforge.net/projects/openmailarchiva/)

**Search and infrastructure**
- OpenSearch: [repository](https://github.com/opensearch-project/OpenSearch) · [document-level security](https://docs.opensearch.org/latest/security/access-control/document-level-security/) · [field masking](https://docs.opensearch.org/latest/security/access-control/field-masking/) · [audit logs](https://docs.opensearch.org/latest/security/audit-logs/index/) · [pagination](https://docs.opensearch.org/latest/search-plugins/searching-data/paginate/) · [percolator](https://docs.opensearch.org/3.8/query-dsl/specialized/percolate/) · [install/heap](https://docs.opensearch.org/latest/install-and-configure/install-opensearch/index/) · [AWS storage sizing](https://docs.aws.amazon.com/opensearch-service/latest/developerguide/bp-storage.html)
- Other search engines: [Elastic subscriptions](https://www.elastic.co/subscriptions) · [Elastic licensing FAQ](https://www.elastic.co/pricing/faq/licensing) · [Meilisearch known limitations](https://www.meilisearch.com/docs/learn/resources/known_limitations)
- Upload, queue and storage: [tusd](https://tus.github.io/tusd/) · [tusd hooks](https://raw.githubusercontent.com/tus/tusd/main/docs/_advanced-topics/hooks.md) · [Uppy tus](https://uppy.io/docs/tus/) · [Celery Redis broker](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html) · [Celery configuration (task_reject_on_worker_lost)](https://docs.celeryq.dev/en/stable/userguide/configuration.html) · [Valkey](https://github.com/valkey-io/valkey) · [Procrastinate](https://github.com/procrastinate-org/procrastinate) · [MinIO README](https://raw.githubusercontent.com/minio/minio/master/README.md) · [SeaweedFS](https://github.com/seaweedfs/seaweedfs) · [Garage](https://git.deuxfleurs.fr/Deuxfleurs/garage)
- Safety and previews: [ClamAV config sample](https://raw.githubusercontent.com/Cisco-Talos/clamav/main/etc/clamd.conf.sample) · [DOMPurify](https://github.com/cure53/DOMPurify) · [nh3](https://github.com/messense/nh3) · [Bleach README](https://raw.githubusercontent.com/mozilla/bleach/main/README.rst) · [MDN iframe](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe) · [MDN CSP](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy) · [RFC 2392](https://www.rfc-editor.org/rfc/rfc2392) · [PDF.js](https://github.com/mozilla/pdf.js) · [Gotenberg](https://github.com/gotenberg/gotenberg) · [Gotenberg CVE-2026-42595](https://advisories.gitlab.com/golang/github.com/gotenberg/gotenberg/v8/CVE-2026-42595/)
- Login and user-interface libraries: [Keycloak](https://github.com/keycloak/keycloak) · [OpenFGA](https://github.com/openfga/openfga) · [TanStack Table](https://github.com/TanStack/table) · [Searchkit](https://github.com/searchkit/searchkit) · [AG Grid row models](https://www.ag-grid.com/react-data-grid/row-models/)

**Classification and enrichment** (not re-checked by the fact-checker)
- Threading and email standards: [JWZ threading](https://www.jwz.org/doc/threading.html) · [RFC 5256](https://www.rfc-editor.org/rfc/rfc5256) · [RFC 3834](https://www.rfc-editor.org/rfc/rfc3834) · [RFC 2369](https://www.rfc-editor.org/rfc/rfc2369) · [Purview email threading](https://learn.microsoft.com/purview/ediscovery-email-threading) · [Relativity email threading](https://help.relativity.com/RelativityOne/Content/Relativity/Analytics/Email_threading.htm) · [EDRM MIH](https://edrm.net/edrm-projects/dupeid/)
- Deterministic tools: [datasketch](https://github.com/ekzhu/datasketch) · [Magika](https://github.com/google/magika) · [lingua-py](https://github.com/pemistahl/lingua-py) · [GlotLID](https://github.com/cisnlp/GlotLID) · [talon](https://github.com/mailgun/talon) · [mail-parser-reply](https://github.com/alfonsrv/mail-parser-reply) · [tldextract](https://github.com/john-kurkowski/tldextract)
- Personal data and entities: [Presidio](https://github.com/data-privacy-stack/presidio) · [Presidio transition](https://raw.githubusercontent.com/data-privacy-stack/presidio/main/docs/project_transition.md) · [Presidio entities](https://presidio.dataprivacystack.org/supported_entities/) · [GLiNER](https://github.com/urchade/GLiNER) · [spaCy speed](https://spacy.io/usage/facts-figures)
- Embeddings and models: [bge-m3](https://huggingface.co/BAAI/bge-m3) · [Qwen3-Embedding](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B) · [static embeddings](https://huggingface.co/blog/static-embeddings) · [jina-embeddings-v3 licence](https://huggingface.co/jinaai/jina-embeddings-v3) · [TEI](https://github.com/huggingface/text-embeddings-inference)
- Topics, labels and categories: [BERTopic](https://github.com/MaartenGr/BERTopic) · [SetFit](https://github.com/huggingface/setfit) · [GLiClass](https://github.com/Knowledgator/GLiClass) · [DeBERTa zero-shot -c](https://huggingface.co/MoritzLaurer/deberta-v3-large-zeroshot-v2.0-c) · [Label Studio](https://github.com/HumanSignal/label-studio)
- Local LLMs: [vLLM](https://github.com/vllm-project/vllm) · [vLLM structured outputs](https://docs.vllm.ai/en/latest/features/structured_outputs.html) · [Red Hat MLPerf v5.1](https://www.redhat.com/de/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results) · [Red Hat vLLM vs Ollama](https://developers.redhat.com/articles/2025/08/08/ollama-vs-vllm-deep-dive-performance-benchmarking) · [Qwen3.5-9B](https://huggingface.co/Qwen/Qwen3.5-9B) · [Gemma 4 E4B](https://huggingface.co/google/gemma-4-E4B-it) · [gpt-oss-20b](https://huggingface.co/openai/gpt-oss-20b)
- Hosted LLM batch: [Anthropic batch processing (pricing, data retention)](https://platform.claude.com/docs/en/build-with-claude/batch-processing)
- Text extraction and OCR: [Apache Tika](https://tika.apache.org/) · [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) · [Tesseract](https://github.com/tesseract-ocr/tesseract) · [Unstructured (telemetry)](https://github.com/Unstructured-IO/unstructured) · [Marker licence](https://github.com/datalab-to/marker)
- Visualisation and test data: [sigma.js](https://github.com/jacomyal/sigma.js) · [Embedding Atlas](https://github.com/apple/embedding-atlas) · [Enron corpus](https://www.cs.cmu.edu/~enron/) · [EDO Enron PST set](https://enrondata.readthedocs.io/en/latest/data/edo-enron-email-pst-dataset/)

**Microsoft 365 / Purview**
- [PST import overview](https://learn.microsoft.com/en-us/purview/importing-pst-files-to-office-365) · [PST import FAQ](https://learn.microsoft.com/en-us/purview/pst-import-faq) · [Network upload](https://learn.microsoft.com/en-us/purview/use-network-upload-to-import-pst-files) · [Auto-expanding archiving](https://learn.microsoft.com/en-us/purview/autoexpanding-archiving) · [Exchange Online limits](https://learn.microsoft.com/en-us/office365/servicedescriptions/exchange-online-service-description/exchange-online-limits) · [Purview eDiscovery](https://learn.microsoft.com/en-us/purview/edisc) · [Search analytics](https://learn.microsoft.com/en-us/purview/edisc-settings-search-analytics)

**Commercial references**
- [Aspose.Email](https://products.aspose.com/email/) · [Intella Connect](https://www.vound-software.com/connect) · [Nuix decryption](https://www.nuix.com/resources/decrypting-email-and-documents-office-365) · [Aid4Mail](https://www.aid4mail.com/) · [MailStore Server](https://www.mailstore.com/en/products/mailstore-server/)

**Governance**
- [NIST IR 8387 (evidence hashing)](https://nvlpubs.nist.gov/nistpubs/ir/2022/NIST.IR.8387.pdf) · [UK ICO: monitoring workers](https://ico.org.uk/for-organisations/uk-gdpr-guidance-and-resources/employment/monitoring-workers/data-protection-and-monitoring-workers/)
