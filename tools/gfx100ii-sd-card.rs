// SPDX-License-Identifier: GPL-2.0-only
// Copyright (c) 2026 Riho-He (open-gfx100ii contributors)
//
// Explicitly licensed under GPL-2.0-only so it links cleanly with upstream
// `openfugaku/openfugaku-tools` (`fujimod-recovery`, formerly `justjake/fujimod`,
// by Jake Teton-Landis and OpenFugaku/FujiMod contributors, GPL-2.0-only).
// See UPSTREAM.md for the GPL-3.0 / GPL-2.0-only repository boundary.

//! Host-side wrapper for open-gfx100ii. Build with python3 scripts/build_packager.py.
//! The caller supplies the recipe JSON. Only the two Slot 2 boot files are exported.

use fujimod_recovery::ram_patch::RamPatches;
use fujimod_recovery::{Recipe, StartupOptions, StartupStop};
use std::{env, fs, io::Write, path::PathBuf};

const USAGE: &str = "Usage: gfx100ii-sd-card sd-boot-v1-startup <recipe.json> <GXUP0006.DAT> <out_dir> [--ram-patches <file>]";

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = env::args().skip(1).collect();
    if args == ["--help"] || args == ["-h"] {
        println!("{USAGE}");
        return Ok(());
    }
    if args.len() < 4 || args[0] != "sd-boot-v1-startup" {
        return Err(USAGE.into());
    }
    let recipe_path = &args[1];
    let dat_path = &args[2];
    let out_dir = PathBuf::from(&args[3]);
    let mut ram_patches_path: Option<PathBuf> = None;
    let mut i = 4;
    while i < args.len() {
        match args[i].as_str() {
            "--ram-patches" => {
                i += 1;
                ram_patches_path = Some(PathBuf::from(
                    args.get(i).ok_or("missing --ram-patches path")?,
                ));
            }
            other => return Err(format!("unknown flag: {other}").into()),
        }
        i += 1;
    }

    let recipe: Recipe = serde_json::from_str(&fs::read_to_string(recipe_path)?)?;
    let source = fs::read(dat_path)?;
    let options = StartupOptions {
        stop: StartupStop::Continue,
        ..StartupOptions::default()
    };
    let files = if let Some(patches_path) = &ram_patches_path {
        let patches = RamPatches::read(patches_path)?;
        recipe.build_startup_with_ram_patches(&source, options, &patches)?
    } else {
        recipe.build_startup_with_options(&source, options)?
    };

    if out_dir.exists() {
        return Err(format!("output directory already exists: {}", out_dir.display()).into());
    }
    if let Some(parent) = out_dir.parent() {
        fs::create_dir_all(parent)?;
    }
    fs::create_dir(&out_dir)?;
    for file in files
        .into_iter()
        .filter(|f| !f.name.eq_ignore_ascii_case(&recipe.update_filename))
    {
        if file.name != "ffboot.bin" && file.name != "marble_init.bin" {
            return Err(format!("unexpected Slot 2 filename: {}", file.name).into());
        }
        fs::File::create_new(out_dir.join(&file.name))?.write_all(&file.bytes)?;
    }
    Ok(())
}
