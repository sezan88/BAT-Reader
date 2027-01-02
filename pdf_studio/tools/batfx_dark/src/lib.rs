use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyByteArray, PyBytes};
use rayon::prelude::*;

const MAX_PIXELS: usize = 25_000_000;

#[inline(always)]
fn clamp01(v: f32) -> f32 {
    if v < 0.0 {
        0.0
    } else if v > 1.0 {
        1.0
    } else {
        v
    }
}

#[inline(always)]
fn pixel_l_delta(r: f32, g: f32, b: f32, white_scale: f32) -> (f32, f32, f32, f32, f32) {
    let sr = clamp01(r * white_scale);
    let sg = clamp01(g * white_scale);
    let sb = clamp01(b * white_scale);
    let cmax = sr.max(sg).max(sb);
    let cmin = sr.min(sg).min(sb);
    let l = 0.5 * (cmax + cmin);
    let delta = cmax - cmin;
    (sr, sg, sb, l, delta)
}

#[inline(always)]
fn invert_pixel(r: f32, g: f32, b: f32, white_scale: f32) -> (f32, f32, f32, f32, f32) {
    let (sr, sg, sb, l, delta) = pixel_l_delta(r, g, b, white_scale);

    let l_inv = clamp01((1.0 - l - 0.03) / 0.97).powf(0.78);

    let eps: f32 = 1e-6;
    let denom_old = if l <= 0.5 { 2.0 * l } else { 2.0 * (1.0 - l) };
    let s = if delta > eps {
        clamp01((delta / denom_old.max(eps)) * 0.90)
    } else {
        0.0
    };

    let denom_new = if l_inv <= 0.5 {
        2.0 * l_inv
    } else {
        2.0 * (1.0 - l_inv)
    };
    let new_delta = s * denom_new;
    let ratio = if delta > eps {
        new_delta / delta.max(eps)
    } else {
        0.0
    };

    let nr = clamp01(l_inv + (sr - l) * ratio);
    let ng = clamp01(l_inv + (sg - l) * ratio);
    let nb = clamp01(l_inv + (sb - l) * ratio);

    let bg_r = 30.0 / 255.0;
    let bg_g = 30.0 / 255.0;
    let bg_b = 46.0 / 255.0;
    let fg_r = 232.0 / 255.0;
    let fg_g = 234.0 / 255.0;
    let fg_b = 242.0 / 255.0;

    let out_r = bg_r + nr * (fg_r - bg_r);
    let out_g = bg_g + ng * (fg_g - bg_g);
    let out_b = bg_b + nb * (fg_b - bg_b);
    (out_r, out_g, out_b, l, delta)
}

#[pyfunction]
#[pyo3(signature = (rgb, width, height, mode, white_scale, photo_boxes))]
fn dark_filter<'py>(
    py: Python<'py>,
    rgb: &[u8],
    width: usize,
    height: usize,
    mode: u8,
    white_scale: f32,
    photo_boxes: Vec<(i32, i32, i32, i32)>,
) -> PyResult<Bound<'py, PyBytes>> {
    if width == 0 || height == 0 {
        return Err(PyValueError::new_err("width and height must be > 0"));
    }
    let pixels = width
        .checked_mul(height)
        .ok_or_else(|| PyValueError::new_err("image dimensions overflow"))?;
    if pixels > MAX_PIXELS {
        return Err(PyValueError::new_err("image exceeds 25,000,000 pixel limit"));
    }
    let expected = pixels
        .checked_mul(3)
        .ok_or_else(|| PyValueError::new_err("image buffer size overflow"))?;
    if rgb.len() != expected {
        return Err(PyValueError::new_err(format!(
            "expected {} bytes, got {}",
            expected,
            rgb.len()
        )));
    }

    let out = py.allow_threads(|| -> Vec<u8> {
        let mut out = vec![0u8; expected];
        let row_bytes = width * 3;
        let inv255 = 1.0_f32 / 255.0;

        if mode == 0 {
            let offset = (12.0_f32 / 255.0) * 0.10;
            out.par_chunks_mut(row_bytes)
                .enumerate()
                .for_each(|(y, out_row)| {
                    let in_row = &rgb[y * row_bytes..(y + 1) * row_bytes];
                    for i in 0..row_bytes {
                        let v = clamp01(in_row[i] as f32 * inv255 * 0.90 + offset);
                        out_row[i] = (v * 255.0) as u8;
                    }
                });
            return out;
        }

        // Pre-filter valid photo boxes and compute white_frac for each box.
        let mut active_boxes: Vec<(usize, usize, usize, usize)> = Vec::new();
        for (x0, y0, x1, y1) in photo_boxes {
            let x0c = x0.max(0).min(width as i32) as usize;
            let y0c = y0.max(0).min(height as i32) as usize;
            let x1c = x1.max(0).min(width as i32) as usize;
            let y1c = y1.max(0).min(height as i32) as usize;
            if x1c < x0c + 16 || y1c < y0c + 16 {
                continue;
            }
            let mut white_cnt: usize = 0;
            let mut total_cnt: usize = 0;
            for by in y0c..y1c {
                let row_off = by * row_bytes;
                for bx in x0c..x1c {
                    let i = row_off + bx * 3;
                    let r = rgb[i] as f32 * inv255;
                    let g = rgb[i + 1] as f32 * inv255;
                    let b = rgb[i + 2] as f32 * inv255;
                    let (_, _, _, l, _) = pixel_l_delta(r, g, b, white_scale);
                    if l > 0.88 {
                        white_cnt += 1;
                    }
                    total_cnt += 1;
                }
            }
            if total_cnt > 0 && (white_cnt as f32 / total_cnt as f32) < 0.35 {
                active_boxes.push((x0c, y0c, x1c, y1c));
            }
        }

        out.par_chunks_mut(row_bytes)
            .enumerate()
            .for_each(|(y, out_row)| {
                let in_row = &rgb[y * row_bytes..(y + 1) * row_bytes];
                for x in 0..width {
                    let i = x * 3;
                    let r = in_row[i] as f32 * inv255;
                    let g = in_row[i + 1] as f32 * inv255;
                    let b = in_row[i + 2] as f32 * inv255;

                    let (mut or, mut og, mut ob, l, delta) =
                        invert_pixel(r, g, b, white_scale);

                    if !active_boxes.is_empty() {
                        for &(x0c, y0c, x1c, y1c) in &active_boxes {
                            if x >= x0c && x < x1c && y >= y0c && y < y1c {
                                let nw = clamp01((l - 0.78) / 0.14)
                                    * clamp01(1.0 - delta / 0.15);
                                let pr = clamp01(r * 0.88);
                                let pg = clamp01(g * 0.88);
                                let pb = clamp01(b * 0.88);
                                or = or * nw + pr * (1.0 - nw);
                                og = og * nw + pg * (1.0 - nw);
                                ob = ob * nw + pb * (1.0 - nw);
                            }
                        }
                    }

                    out_row[i] = (clamp01(or) * 255.0) as u8;
                    out_row[i + 1] = (clamp01(og) * 255.0) as u8;
                    out_row[i + 2] = (clamp01(ob) * 255.0) as u8;
                }
            });

        out
    });

    Ok(PyBytes::new(py, &out))
}

#[pyfunction]
#[pyo3(signature = (rgb, width, height))]
fn sepia_filter<'py>(
    py: Python<'py>,
    rgb: &[u8],
    width: usize,
    height: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    if width == 0 || height == 0 {
        return Err(PyValueError::new_err("width and height must be > 0"));
    }
    let pixels = width
        .checked_mul(height)
        .ok_or_else(|| PyValueError::new_err("image dimensions overflow"))?;
    if pixels > MAX_PIXELS {
        return Err(PyValueError::new_err("image exceeds 25,000,000 pixel limit"));
    }
    let expected = pixels
        .checked_mul(3)
        .ok_or_else(|| PyValueError::new_err("image buffer size overflow"))?;
    if rgb.len() != expected {
        return Err(PyValueError::new_err(format!(
            "expected {} bytes, got {}",
            expected,
            rgb.len()
        )));
    }

    let out = py.allow_threads(|| -> Vec<u8> {
        let mut out = vec![0u8; expected];
        let row_bytes = width * 3;
        let tr: f32 = 244.0 / 255.0;
        let tg: f32 = 236.0 / 255.0;
        let tb: f32 = 216.0 / 255.0;

        out.par_chunks_mut(row_bytes)
            .enumerate()
            .for_each(|(y, out_row)| {
                let in_row = &rgb[y * row_bytes..(y + 1) * row_bytes];
                for x in 0..width {
                    let i = x * 3;
                    out_row[i] = (in_row[i] as f32 * tr).clamp(0.0, 255.0) as u8;
                    out_row[i + 1] = (in_row[i + 1] as f32 * tg).clamp(0.0, 255.0) as u8;
                    out_row[i + 2] = (in_row[i + 2] as f32 * tb).clamp(0.0, 255.0) as u8;
                }
            });

        out
    });

    Ok(PyBytes::new(py, &out))
}

const MAX_OPS: usize = 20_000;

fn blend_groups_inplace(
    out: &mut [u8],
    width: usize,
    height: usize,
    groups: &[(Vec<(i32, i32, i32, i32)>, (u8, u8, u8), f32)],
) {
    let row_bytes = width * 3;
    let wi = width as i32;
    let hi = height as i32;

    for (rects, (sr, sg, sb), opacity) in groups {
        let op = if opacity.is_finite() {
            opacity.clamp(0.0, 1.0)
        } else {
            0.0
        };
        if op <= 0.0 {
            continue;
        }
        let sr_u = *sr as u32;
        let sg_u = *sg as u32;
        let sb_u = *sb as u32;

        for &(rx0, ry0, rx1, ry1) in rects {
            let x0 = rx0.min(rx1).max(0).min(wi) as usize;
            let y0 = ry0.min(ry1).max(0).min(hi) as usize;
            let x1 = rx0.max(rx1).max(0).min(wi) as usize;
            let y1 = ry0.max(ry1).max(0).min(hi) as usize;
            if x1 <= x0 || y1 <= y0 {
                continue;
            }

            let slice_start = y0 * row_bytes;
            let slice_end = y1 * row_bytes;
            out[slice_start..slice_end]
                .par_chunks_mut(row_bytes)
                .for_each(|row| {
                    for x in x0..x1 {
                        let i = x * 3;
                        let cr = row[i];
                        let cg = row[i + 1];
                        let cb = row[i + 2];
                        let mr = ((cr as u32 * sr_u) / 255) as u8;
                        let mg = ((cg as u32 * sg_u) / 255) as u8;
                        let mb = ((cb as u32 * sb_u) / 255) as u8;
                        if op >= 1.0 {
                            row[i] = mr;
                            row[i + 1] = mg;
                            row[i + 2] = mb;
                        } else {
                            row[i] = (cr as f32 + op * (mr as f32 - cr as f32)) as u8;
                            row[i + 1] = (cg as f32 + op * (mg as f32 - cg as f32)) as u8;
                            row[i + 2] = (cb as f32 + op * (mb as f32 - cb as f32)) as u8;
                        }
                    }
                });
        }
    }
}

#[pyfunction]
#[pyo3(signature = (rgb, width, height, groups))]
fn multiply_highlights_inplace(
    py: Python<'_>,
    rgb: &Bound<'_, PyByteArray>,
    width: usize,
    height: usize,
    groups: Vec<(Vec<(i32, i32, i32, i32)>, (u8, u8, u8), f32)>,
) -> PyResult<()> {
    if width == 0 || height == 0 {
        return Err(PyValueError::new_err("width and height must be > 0"));
    }
    let pixels = width
        .checked_mul(height)
        .ok_or_else(|| PyValueError::new_err("image dimensions overflow"))?;
    if pixels > MAX_PIXELS {
        return Err(PyValueError::new_err("image exceeds 25,000,000 pixel limit"));
    }
    let expected = pixels
        .checked_mul(3)
        .ok_or_else(|| PyValueError::new_err("image buffer size overflow"))?;
    if rgb.len() != expected {
        return Err(PyValueError::new_err(format!(
            "expected {} bytes, got {}",
            expected,
            rgb.len()
        )));
    }
    let mut total_rects: usize = 0;
    for (rects, _, _) in &groups {
        total_rects = total_rects
            .checked_add(rects.len())
            .ok_or_else(|| PyValueError::new_err("rect count overflow"))?;
        if total_rects > MAX_OPS {
            return Err(PyValueError::new_err("too many highlight rects (max 20,000)"));
        }
    }

    // SAFETY: GIL is held when obtaining the slice and released only while no Python
    // code can access or resize `rgb` inside `allow_threads`.
    let buf: &mut [u8] = unsafe { rgb.as_bytes_mut() };
    py.allow_threads(|| {
        blend_groups_inplace(buf, width, height, &groups);
    });
    Ok(())
}

#[pyfunction]
#[pyo3(signature = (rgb, width, height, groups))]
fn multiply_highlights<'py>(
    py: Python<'py>,
    rgb: &[u8],
    width: usize,
    height: usize,
    groups: Vec<(Vec<(i32, i32, i32, i32)>, (u8, u8, u8), f32)>,
) -> PyResult<Bound<'py, PyBytes>> {
    if width == 0 || height == 0 {
        return Err(PyValueError::new_err("width and height must be > 0"));
    }
    let pixels = width
        .checked_mul(height)
        .ok_or_else(|| PyValueError::new_err("image dimensions overflow"))?;
    if pixels > MAX_PIXELS {
        return Err(PyValueError::new_err("image exceeds 25,000,000 pixel limit"));
    }
    let expected = pixels
        .checked_mul(3)
        .ok_or_else(|| PyValueError::new_err("image buffer size overflow"))?;
    if rgb.len() != expected {
        return Err(PyValueError::new_err(format!(
            "expected {} bytes, got {}",
            expected,
            rgb.len()
        )));
    }
    let mut total_rects: usize = 0;
    for (rects, _, _) in &groups {
        total_rects = total_rects
            .checked_add(rects.len())
            .ok_or_else(|| PyValueError::new_err("rect count overflow"))?;
        if total_rects > MAX_OPS {
            return Err(PyValueError::new_err("too many highlight rects (max 20,000)"));
        }
    }

    let out = py.allow_threads(|| -> Vec<u8> {
        let mut out = rgb.to_vec();
        blend_groups_inplace(&mut out, width, height, &groups);
        out
    });

    Ok(PyBytes::new(py, &out))
}

#[pyfunction]
#[pyo3(signature = (width, height, ops))]
fn paint_overlay<'py>(
    py: Python<'py>,
    width: usize,
    height: usize,
    ops: Vec<(u8, f32, f32, f32, f32, u8, u8, u8, u8)>,
) -> PyResult<Option<(usize, usize, usize, usize, Bound<'py, PyBytes>)>> {
    if width == 0 || height == 0 {
        return Err(PyValueError::new_err("width and height must be > 0"));
    }
    let pixels = width
        .checked_mul(height)
        .ok_or_else(|| PyValueError::new_err("image dimensions overflow"))?;
    if pixels > MAX_PIXELS {
        return Err(PyValueError::new_err("image exceeds 25,000,000 pixel limit"));
    }
    if ops.len() > MAX_OPS {
        return Err(PyValueError::new_err("too many overlay ops (max 20,000)"));
    }

    let result = py.allow_threads(|| -> Option<(usize, usize, usize, usize, Vec<u8>)> {
        let wi = width as i32;
        let hi = height as i32;

        // Filter valid ops and compute tight bounding box in page coordinates
        let mut valid: Vec<(u8, i32, i32, i32, i32, [u8; 4])> = Vec::new();
        let mut min_x = wi;
        let mut min_y = hi;
        let mut max_x: i32 = -1;
        let mut max_y: i32 = -1;

        for (kind, fx0, fy0, fx1, fy1, r, g, b, a) in ops {
            if !fx0.is_finite() || !fy0.is_finite() || !fx1.is_finite() || !fy1.is_finite() {
                continue;
            }
            if fx1 < fx0 || fy1 < fy0 {
                continue;
            }
            let x0 = fx0 as i32;
            let y0 = fy0 as i32;
            let x1 = fx1 as i32;
            let y1 = fy1 as i32;
            let cx0 = x0.max(0);
            let cy0 = y0.max(0);
            let cx1 = x1.min(wi - 1);
            let cy1 = y1.min(hi - 1);
            if cx1 < cx0 || cy1 < cy0 {
                continue;
            }
            if cx0 < min_x {
                min_x = cx0;
            }
            if cy0 < min_y {
                min_y = cy0;
            }
            if cx1 > max_x {
                max_x = cx1;
            }
            if cy1 > max_y {
                max_y = cy1;
            }
            valid.push((kind, x0, y0, x1, y1, [r, g, b, a]));
        }

        if valid.is_empty() || max_x < min_x || max_y < min_y {
            return None;
        }

        let bx = min_x as usize;
        let by = min_y as usize;
        let bw = (max_x - min_x + 1) as usize;
        let bh = (max_y - min_y + 1) as usize;
        let row_bytes = bw * 4;
        let mut buf = vec![0u8; bh * row_bytes];

        buf.par_chunks_mut(row_bytes)
            .enumerate()
            .for_each(|(local_y, row)| {
                let py_i = min_y + local_y as i32;
                for &(kind, x0, y0, x1, y1, rgba) in &valid {
                    if py_i < y0 || py_i > y1 {
                        continue;
                    }
                    if kind == 0 {
                        // Filled rectangle: overwrite earlier pixels (matches ImageDraw RGBA)
                        let sx0 = x0.max(min_x);
                        let sx1 = x1.min(max_x);
                        if sx1 < sx0 {
                            continue;
                        }
                        for px_i in sx0..=sx1 {
                            let i = (px_i - min_x) as usize * 4;
                            row[i..i + 4].copy_from_slice(&rgba);
                        }
                    } else if kind == 1 {
                        // Filled ellipse matching Pillow integer bounds
                        let rx = (x1 - x0) as f64 * 0.5;
                        let ry = (y1 - y0) as f64 * 0.5;
                        let cx = (x0 + x1) as f64 * 0.5;
                        let cy = (y0 + y1) as f64 * 0.5;
                        let sx0 = x0.max(min_x);
                        let sx1 = x1.min(max_x);
                        if sx1 < sx0 {
                            continue;
                        }
                        for px_i in sx0..=sx1 {
                            let inside = if rx <= 0.0 || ry <= 0.0 {
                                true
                            } else {
                                let dx = (px_i as f64 - cx) / (rx + 0.5);
                                let dy = (py_i as f64 - cy) / (ry + 0.5);
                                (dx * dx + dy * dy) <= 1.0
                            };
                            if inside {
                                let i = (px_i - min_x) as usize * 4;
                                row[i..i + 4].copy_from_slice(&rgba);
                            }
                        }
                    }
                }
            });

        Some((bx, by, bw, bh, buf))
    });

    Ok(result.map(|(x, y, w, h, buf)| (x, y, w, h, PyBytes::new(py, &buf))))
}

#[pymodule]
fn batfx_dark(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dark_filter, m)?)?;
    m.add_function(wrap_pyfunction!(sepia_filter, m)?)?;
    m.add_function(wrap_pyfunction!(multiply_highlights, m)?)?;
    m.add_function(wrap_pyfunction!(multiply_highlights_inplace, m)?)?;
    m.add_function(wrap_pyfunction!(paint_overlay, m)?)?;
    Ok(())
}
