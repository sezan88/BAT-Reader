use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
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

#[pymodule]
fn batfx_dark(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dark_filter, m)?)?;
    Ok(())
}
