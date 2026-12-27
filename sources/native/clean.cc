// Voice-band normalization equivalent to duplex_audio.voice_pcm.
// Pad only to the next FFT-friendly length so a long clause with a
// prime frame count never triggers a quadratic transform.
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <kissfft/kiss_fftr.h>
#include <stdexcept>
#include <vector>

void prepare(std::vector<float>& wave) {
  const int samples = int(wave.size());
  for (float v : wave)
    if (!std::isfinite(v) || std::abs(v) > 40000.f) throw std::runtime_error("level");
  const int n = 2 * kiss_fft_next_fast_size((samples + 1) / 2);
  std::vector<kiss_fft_cpx> spectrum(n / 2 + 1);
  wave.resize(n, 0.f);
  kiss_fftr_cfg fft = kiss_fftr_alloc(n, 0, nullptr, nullptr);
  if (!fft) throw std::bad_alloc();
  kiss_fftr(fft, wave.data(), spectrum.data());
  std::free(fft);
  for (int i = 0; i <= n / 2; i++) {
    float g = std::clamp((16000.f * i / n - 70.f) / 90.f, 0.f, 1.f) / n;
    spectrum[i].r *= g;
    spectrum[i].i *= g;
  }
  fft = kiss_fftr_alloc(n, 1, nullptr, nullptr);
  if (!fft) throw std::bad_alloc();
  kiss_fftri(fft, spectrum.data(), wave.data());
  std::free(fft);
  wave.resize(samples);
  std::vector<float> magnitudes;
  magnitudes.reserve(samples);
  for (float v : wave) magnitudes.push_back(std::abs(v));
  size_t k = static_cast<size_t>((samples - 1) * .9993);
  std::nth_element(magnitudes.begin(), magnitudes.begin() + k, magnitudes.end());
  float gain = std::min(750.f, 19900.f / std::max(magnitudes[k], 1.f));
  for (float& v : wave)
    v = static_cast<int16_t>(std::clamp(v * gain, -32767.f, 32767.f)) / 32768.f;
}
