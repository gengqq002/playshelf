//! Read-only adapter for the v12.6.30 ps5upload-fpkg streaming verifier.
use ps5upload_fpkg::cnt::{self, Cnt, EntryDigest};
use ps5upload_fpkg::crypto::{sha3, DEFAULT_PASSCODE};
use ps5upload_fpkg::verify::{verify_streaming_fused, Report};
use ps5upload_fpkg::{fih, PkgFile};
use serde_json::json;
use std::path::Path;
use std::time::{Duration, Instant};

// LibProsperoPKG's SystemMediaIds also includes pic1.png and pic2.png.
// The extended PlayGo rollup observed in packages includes scenario entry 0x3000.
// v12.6.30 omits these entries from its reconstructed rollup formulas.
const SYSTEM_IDS: &[u32] = &[
    0x1006, 0x100D, 0x1200, 0x1220, 0x1240, 0x1280, 0x12A0, 0x12C0, 0x2040, 0x2060,
];
const PLAYGO_IDS: &[u32] = &[0x1001, 0x2010, 0x2011, 0x3000];

fn extended_general_digest(cnt: &Cnt, slot: usize, ids: &[u32]) -> bool {
    let Some(general) = cnt.entry(cnt::ids::GENERAL_DIGESTS) else {
        return false;
    };
    let Some(table) = cnt.entry(cnt::ids::DIGESTS) else {
        return false;
    };
    let Some(expected) = cnt.payload(general).get(0x20 + slot * 32..0x40 + slot * 32) else {
        return false;
    };
    let mut concatenated = Vec::new();
    for id in ids {
        if let Some(index) = cnt.entries.iter().position(|entry| entry.id == *id) {
            let Some(digest) = cnt.payload(table).get(index * 32..(index + 1) * 32) else {
                return false;
            };
            concatenated.extend_from_slice(digest);
        }
    }
    !concatenated.is_empty() && sha3(&concatenated).as_slice() == expected
}

fn correct_extended_rollups(cnt: &Cnt, report: &mut Report) {
    let supported = |name: &str| {
        matches!(
            name,
            "cnt general digest system" | "cnt general digest playgo"
        )
    };
    // Every other full-stream check must already pass. Revalidate the entries
    // and their digest table before using those digests in the corrected sums.
    if cnt.content_id != report.content_id
        || report
            .checks
            .iter()
            .any(|check| !check.ok && !supported(&check.name))
        || !cnt.package_digest_ok()
        || !cnt.digest_table_digest_ok()
        || cnt.entry_digests().is_empty()
        || cnt
            .entry_digests()
            .iter()
            .any(|(_, verdict)| *verdict == EntryDigest::Mismatch)
    {
        return;
    }
    for check in report.checks.iter_mut().filter(|check| !check.ok) {
        let matched = match check.name.as_str() {
            "cnt general digest system" => extended_general_digest(cnt, 3, SYSTEM_IDS),
            "cnt general digest playgo" => extended_general_digest(cnt, 6, PLAYGO_IDS),
            _ => false,
        };
        if matched {
            check.ok = true;
            check.detail = "verified with all present metadata entries".into();
        }
    }
}

fn check_extended_rollups(path: &Path, report: &mut Report) -> ps5upload_fpkg::Result<()> {
    if report.ok() {
        return Ok(());
    }
    let mut file = PkgFile::open(path)?;
    let header = fih::parse(&file.read_at(0, fih::HEADER_LEN)?)?;
    let cnt = cnt::read(&mut file, header.cnt_offset)?;
    correct_extended_rollups(&cnt, report);
    Ok(())
}

fn main() {
    let mut args = std::env::args_os().skip(1);
    let Some(path) = args.next() else {
        std::process::exit(2);
    };
    if args.next().is_some() {
        std::process::exit(2);
    }
    let mut last_event = None;
    let mut sweep = (0, 0);
    let result = verify_streaming_fused(Path::new(&path), DEFAULT_PASSCODE, &mut |done, total| {
        sweep = (done, total);
        let now = Instant::now();
        if done == total
            || last_event.is_none_or(|t| now.duration_since(t) >= Duration::from_secs(1))
        {
            println!(
                "{}",
                json!({"scope": "whole_file", "done": done, "total": total})
            );
            last_event = Some(now);
        }
    });
    let Ok(full) = result else {
        println!("{}", json!({"ok": false, "reason": "invalid_image"}));
        std::process::exit(1);
    };
    let mut report = full.report;
    if check_extended_rollups(Path::new(&path), &mut report).is_err() {
        println!("{}", json!({"ok": false, "reason": "invalid_image"}));
        std::process::exit(1);
    }
    let block_check = report.checks.iter().find(|check| {
        matches!(
            check.name.as_str(),
            "outer blocks match their imagedigs entry"
                | "outer blocks decrypt to their imagedigs entry"
        )
    });
    let ok = report.ok()
        && block_check.is_some_and(|c| c.ok)
        && full.verified_bytes > 0
        && sweep.0 == full.file_size
        && sweep.1 == full.file_size;
    if !ok {
        let reason = if block_check.is_some_and(|c| !c.ok) {
            "block_digest"
        } else {
            "package_structure"
        };
        let failed_count = report.checks.iter().filter(|c| !c.ok).count();
        // In v12.6.30 the check names are fixed labels or numeric inode/entry
        // IDs. The free-form details can include names read from a package.
        let failures: Vec<_> = report
            .checks
            .iter()
            .filter(|c| !c.ok)
            .take(12)
            .map(|c| {
                let verdict = match c.name.as_str() {
                    "si playgo-chunk.crc" if c.detail.ends_with(" missing") => "missing",
                    "si zip present" => "missing",
                    "si playgo-chunk.crc" => "mismatch",
                    _ => "failed",
                };
                json!({"name": c.name, "verdict": verdict})
            })
            .collect();
        println!(
            "{}",
            json!({
                "ok": false, "reason": reason, "method": "ps5_fih_full",
                "checks": report.checks.len(), "failed_count": failed_count,
                "failed_checks": failures, "swept_bytes": sweep.0,
                "block_digest_passed": block_check.is_some_and(|c| c.ok)
            })
        );
        std::process::exit(1);
    }
    println!(
        "{}",
        json!({"method": "ps5_fih_full", "ok": ok, "checks": report.checks.len(),
                          "verified_bytes": full.verified_bytes, "content_id": report.content_id,
                          "scan_method": "single_pass", "file_size": full.file_size,
                          "hashed_bytes": full.file_size, "md5": full.md5, "sha256": full.sha256})
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    use ps5upload_fpkg::build::{self, BuildRequest};
    use ps5upload_fpkg::verify::verify_streaming;
    use ps5upload_fpkg::verify::Check;
    use sha2::{Digest, Sha256};

    fn fixture(ids: &[u32], slot: usize) -> Cnt {
        let mut payloads = vec![
            (cnt::ids::DIGESTS, Vec::new()),
            (cnt::ids::GENERAL_DIGESTS, vec![0; 480]),
        ];
        payloads.extend(
            ids.iter()
                .map(|id| (*id, format!("metadata-{id}").into_bytes())),
        );
        let combined: Vec<u8> = payloads
            .iter()
            .skip(2)
            .flat_map(|(_, data)| sha3(data))
            .collect();
        payloads[1].1[0x20 + slot * 32..0x40 + slot * 32].copy_from_slice(&sha3(&combined));
        payloads[0].1 = vec![0; payloads.len() * 32];
        let mut bytes = vec![0u8; 0x3000];
        bytes[..4].copy_from_slice(&0x7F43_4E54u32.to_be_bytes());
        bytes[0x10..0x14].copy_from_slice(&(payloads.len() as u32).to_be_bytes());
        bytes[0x18..0x1C].copy_from_slice(&0x2000u32.to_be_bytes());
        let id = b"UP0000-PPSA01234_00-TESTGAME00000000";
        bytes[0x40..0x40 + id.len()].copy_from_slice(id);
        for (index, (id, payload)) in payloads.iter().enumerate() {
            let row = 0x2000 + index * 32;
            let offset = bytes.len() as u32;
            bytes[row..row + 4].copy_from_slice(&id.to_be_bytes());
            bytes[row + 16..row + 20].copy_from_slice(&offset.to_be_bytes());
            bytes[row + 20..row + 24].copy_from_slice(&(payload.len() as u32).to_be_bytes());
            bytes.extend_from_slice(payload);
        }
        for (index, (_, payload)) in payloads.iter().enumerate().skip(1) {
            bytes[0x3000 + index * 32..0x3000 + (index + 1) * 32].copy_from_slice(&sha3(payload));
        }
        let table_digest = sha3(&bytes[0x3000..0x3000 + payloads.len() * 32]);
        bytes[0x140..0x160].copy_from_slice(&table_digest);
        let header_digest = sha3(&bytes[..0xFE0]);
        bytes[0xFE0..0x1000].copy_from_slice(&header_digest);
        Cnt::from_bytes(bytes).unwrap()
    }

    fn report(cnt: &Cnt, name: &str) -> Report {
        Report {
            content_id: cnt.content_id.clone(),
            checks: vec![Check {
                name: name.into(),
                ok: false,
                detail: String::new(),
            }],
        }
    }

    #[test]
    fn verifies_system_with_both_extra_png_entries() {
        let cnt = fixture(SYSTEM_IDS, 3);
        let mut report = report(&cnt, "cnt general digest system");
        assert!(!extended_general_digest(
            &cnt,
            3,
            &cnt::ids::SYSTEM_DIGEST_IDS
        ));
        correct_extended_rollups(&cnt, &mut report);
        assert!(report.ok());
    }

    #[test]
    fn verifies_playgo_with_scenario_entry() {
        let cnt = fixture(PLAYGO_IDS, 6);
        let mut report = report(&cnt, "cnt general digest playgo");
        assert!(!extended_general_digest(&cnt, 6, &PLAYGO_IDS[..3]));
        correct_extended_rollups(&cnt, &mut report);
        assert!(report.ok());
    }

    #[test]
    fn accepts_packages_without_optional_entries() {
        for (ids, slot) in [
            (cnt::ids::SYSTEM_DIGEST_IDS.as_slice(), 3),
            (&PLAYGO_IDS[..3], 6),
        ] {
            let cnt = fixture(ids, slot);
            let expanded = if slot == 3 { SYSTEM_IDS } else { PLAYGO_IDS };
            assert!(extended_general_digest(&cnt, slot, expanded));
        }
    }

    #[test]
    fn does_not_correct_a_changed_metadata_payload() {
        let mut cnt = fixture(PLAYGO_IDS, 6);
        let offset = cnt.entry(0x3000).unwrap().offset as usize;
        cnt.bytes[offset] ^= 1;
        let mut report = report(&cnt, "cnt general digest playgo");
        correct_extended_rollups(&cnt, &mut report);
        assert!(!report.ok());
    }

    #[test]
    fn does_not_correct_a_changed_rollup_or_digest_table() {
        for id in [cnt::ids::GENERAL_DIGESTS, cnt::ids::DIGESTS] {
            let mut cnt = fixture(SYSTEM_IDS, 3);
            let offset = cnt.entry(id).unwrap().offset as usize;
            cnt.bytes[offset + 0x20] ^= 1;
            let mut report = report(&cnt, "cnt general digest system");
            correct_extended_rollups(&cnt, &mut report);
            assert!(!report.ok());
        }
    }

    #[test]
    fn rejects_wrong_rollup_even_with_valid_entry_table_and_header() {
        let mut cnt = fixture(SYSTEM_IDS, 3);
        let general = cnt.entry(cnt::ids::GENERAL_DIGESTS).unwrap().offset as usize;
        cnt.bytes[general + 0x20 + 3 * 32] ^= 1;
        let table = cnt.entry(cnt::ids::DIGESTS).unwrap().offset as usize;
        let refreshed: Vec<_> = cnt
            .entries
            .iter()
            .enumerate()
            .filter(|(_, entry)| entry.id != cnt::ids::DIGESTS)
            .map(|(index, entry)| (index, sha3(cnt.payload(entry))))
            .collect();
        for (index, digest) in refreshed {
            cnt.bytes[table + index * 32..table + (index + 1) * 32].copy_from_slice(&digest);
        }
        let table_digest = sha3(cnt.payload(cnt.entry(cnt::ids::DIGESTS).unwrap()));
        cnt.bytes[0x140..0x160].copy_from_slice(&table_digest);
        let header_digest = sha3(&cnt.bytes[..0xFE0]);
        cnt.bytes[0xFE0..0x1000].copy_from_slice(&header_digest);
        assert!(cnt.package_digest_ok());
        assert!(cnt.digest_table_digest_ok());
        assert!(cnt
            .entry_digests()
            .iter()
            .all(|(_, value)| *value != EntryDigest::Mismatch));
        let mut report = report(&cnt, "cnt general digest system");
        correct_extended_rollups(&cnt, &mut report);
        assert!(!report.ok());
    }

    #[test]
    fn preserves_unrelated_full_verification_failure() {
        let cnt = fixture(PLAYGO_IDS, 6);
        let mut report = report(&cnt, "cnt general digest playgo");
        report.checks.push(Check {
            name: "si playgo-chunk.crc".into(),
            ok: false,
            detail: String::new(),
        });
        correct_extended_rollups(&cnt, &mut report);
        assert!(report.checks.iter().all(|check| !check.ok));
    }

    #[test]
    fn rejects_changed_content_identity() {
        let cnt = fixture(PLAYGO_IDS, 6);
        let mut report = report(&cnt, "cnt general digest playgo");
        report.content_id.push('X');
        correct_extended_rollups(&cnt, &mut report);
        assert!(!report.ok());
    }

    #[test]
    fn fused_scan_matches_full_verification_and_hashes_built_package() {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let root =
            std::env::temp_dir().join(format!("playshelf-fused-{}-{nonce}", std::process::id()));
        let source = root.join("source");
        let output = root.join("output");
        std::fs::create_dir_all(source.join("sce_sys")).unwrap();
        std::fs::create_dir_all(&output).unwrap();
        std::fs::write(source.join("eboot.bin"), vec![0xAB; 600 * 1024]).unwrap();
        std::fs::write(source.join("sce_sys/param.json"), br#"{"contentId":"UP0000-PPSA01234_00-TESTGAME00000000","titleId":"PPSA01234","contentVersion":"01.001.000","applicationCategoryType":0,"attributePub":0}"#).unwrap();
        let request = BuildRequest {
            time: Some((1_700_000_000, 0)),
            seed: Some([0x42; 16]),
            kraken: false,
            ..BuildRequest::new(&source, &output)
        };
        let built = build::build(&request, &mut |_| {}).unwrap();
        let original = std::fs::read(&built.path).unwrap();
        let mut events = Vec::new();
        let full = verify_streaming_fused(&built.path, DEFAULT_PASSCODE, &mut |done, total| {
            events.push((done, total))
        })
        .unwrap();
        let old = verify_streaming(&built.path, DEFAULT_PASSCODE, &mut |_, _| {}).unwrap();
        assert!(old.ok(), "{old}");
        assert!(full.report.ok(), "{}", full.report);
        assert_eq!(old.checks.len(), full.report.checks.len());
        for (old, new) in old.checks.iter().zip(&full.report.checks) {
            assert_eq!((&old.name, old.ok), (&new.name, new.ok));
        }
        assert_eq!(full.file_size, original.len() as u64);
        let hex = |value: &[u8]| {
            value
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect::<String>()
        };
        assert_eq!(full.md5, hex(&md5::Md5::digest(&original)));
        assert_eq!(full.sha256, hex(&Sha256::digest(&original)));
        assert!(events
            .windows(2)
            .all(|pair| pair[0].0 <= pair[1].0 && pair[0].1 == pair[1].1));
        assert_eq!(
            events.last(),
            Some(&(original.len() as u64, original.len() as u64))
        );
        let header = fih::parse(&original[..fih::HEADER_LEN]).unwrap();
        assert_eq!(full.verified_bytes, header.pfs_size);
        if let Ok(path) = std::env::var("PLAYSHELF_FIH_TEST_OUTPUT") {
            std::fs::write(path, &original).unwrap();
        }

        let mut pkg = PkgFile::open(&built.path).unwrap();
        let si = ps5upload_fpkg::si::read(&mut pkg).unwrap().unwrap();
        let crc_member = si
            .members
            .iter()
            .find(|entry| entry.name.ends_with("/playgo-chunk.crc"))
            .unwrap();
        for offset in [header.pfs_offset as usize + 123, crc_member.offset as usize] {
            let mut changed = original.clone();
            changed[offset] ^= 1;
            std::fs::write(&built.path, changed).unwrap();
            let accepted_old = verify_streaming(&built.path, DEFAULT_PASSCODE, &mut |_, _| {})
                .is_ok_and(|report| report.ok());
            let accepted_new =
                verify_streaming_fused(&built.path, DEFAULT_PASSCODE, &mut |_, _| {})
                    .is_ok_and(|full| full.report.ok());
            assert!(
                !accepted_old && !accepted_new,
                "corruption at {offset} accepted"
            );
        }
        std::fs::write(&built.path, &original[..original.len() - 7]).unwrap();
        assert!(
            !verify_streaming_fused(&built.path, DEFAULT_PASSCODE, &mut |_, _| {})
                .is_ok_and(|full| full.report.ok())
        );
        // SI ZIP payload CRC remains checked by package_integrity.py. A change
        // there must at least change the whole-file digest emitted by the scan.
        let member = si
            .members
            .iter()
            .find(|entry| !entry.name.ends_with("/playgo-chunk.crc") && entry.size > 0)
            .unwrap();
        let mut changed = original.clone();
        changed[member.offset as usize] ^= 1;
        std::fs::write(&built.path, changed).unwrap();
        let changed =
            verify_streaming_fused(&built.path, DEFAULT_PASSCODE, &mut |_, _| {}).unwrap();
        assert_ne!(changed.sha256, full.sha256);
        std::fs::remove_dir_all(root).unwrap();
    }
}
