// LX06 mono speech extractor, 20 ms packets. The host retains turn control.
// No microphone, network, storage, persistent state or house controls.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fstream>
#include <numeric>
#include <stdexcept>
#include <vector>
#include <kissfft/kiss_fftr.h>
#include <speex/speex_echo.h>
#include <webrtc/common_audio/vad/include/webrtc_vad.h>
#include "vad16.h"

namespace {
constexpr int F = 320;
constexpr int R = 64;
constexpr int T = 768;
using Frame = std::array<float, F>;
void require(bool ok) {
  if (!ok) throw std::runtime_error("audio processing");
}
int16_t sample(float v) { return static_cast<int16_t>(std::clamp(v, -32767.f, 32767.f)); }
float power(const Frame& f) {
  return std::sqrt(std::inner_product(f.begin(), f.end(), f.begin(), 0.f) / F);
}

// Convert the raw 6+2 sums to a comparison against the measured response.
// Track only when mic and playback are strongly correlated. The alignment
// can drift in either direction, within four milliseconds of the reference.
class Alignment {
  std::array<float, T> ir{};
  std::array<float, T - 1> past{};
  std::array<float, R> ear{}, wire{};
  std::array<float, 2 * R> predicted{};
  int shift = R;
  float gain = 1;
  std::deque<std::pair<int, float>> matches;
  std::deque<double> quality;
  double spread = .02;

 public:
  double fit = 0;
  Alignment(const char* path, int index) {
    std::ifstream in(path, std::ios::binary);
    in.seekg(index * sizeof(ir));
    require(bool(in.read((char*)ir.data(), sizeof(ir))) && (!index || in.peek() == EOF));
    const float norm = std::inner_product(ir.begin(), ir.end(), ir.begin(), 0.f);
    require(std::isfinite(norm) && norm > 0 && norm < 64.f);
    std::reverse(ir.begin(), ir.end());
  }
  bool mismatch() const { return spread > .0004; }
  bool align(Frame& mic, Frame& ref, Frame& est) {
    std::array<float, T - 1 + F> u;
    std::copy(past.begin(), past.end(), u.begin());
    std::copy(ref.begin(), ref.end(), u.begin() + T - 1);
    std::copy(u.begin() + F, u.end(), past.begin());
    std::array<float, F + 2 * R> y;
    std::copy(predicted.begin(), predicted.end(), y.begin());
    for (int i = 0; i < F; i++) {
      float a = 0, b = 0, c = 0, d = 0;
      for (int j = 0; j < T; j += 4) {
        a += u[i + j] * ir[j];
        b += u[i + j + 1] * ir[j + 1];
        c += u[i + j + 2] * ir[j + 2];
        d += u[i + j + 3] * ir[j + 3];
      }
      y[2 * R + i] = (a + b) + (c + d);
    }
    std::copy(y.begin() + F, y.end(), predicted.begin());
    std::rotate(mic.begin(), mic.end() - R, mic.end());
    std::rotate(ref.begin(), ref.end() - R, ref.end());
    std::swap_ranges(ear.begin(), ear.end(), mic.begin());
    std::swap_ranges(wire.begin(), wire.end(), ref.begin());
    const float average = std::accumulate(mic.begin(), mic.end(), 0.f) / F;
    Frame probe;
    for (int i = 0; i < F; i++) probe[i] = mic[i] - average;
    const float xx = std::inner_product(probe.begin(), probe.end(), probe.begin(), 0.f);
    fit = 0;
    bool echo = false;
    if (xx > F && std::inner_product(y.begin(), y.end(), y.begin(), 0.f) > F * 4) {
      double best = 0, ratio = 1;
      int idx = R;
      double ss = std::inner_product(y.begin(), y.begin() + F, y.begin(), 0.);
      double sum = std::accumulate(y.begin(), y.begin() + F, 0.);
      for (int k = 0; k <= 2 * R; k++) {
        if (k) {
          ss += double(y[k - 1 + F]) * y[k - 1 + F] - double(y[k - 1]) * y[k - 1];
          sum += double(y[k - 1 + F]) - double(y[k - 1]);
        }
        double yy = ss - sum * sum / F;
        const float xy = std::inner_product(probe.begin(), probe.end(), y.begin() + k, 0.f);
        const double projected = double(xy) * xy / std::max(1., yy);
        if (projected > best) {
          best = projected;
          ratio = xy / std::max(1., yy);
          idx = k;
        }
      }
      if (best >= .84 * xx && ratio >= .25 && ratio <= 3.5) {
        if (xx > F * 24 * 24) fit = std::min(1., best / xx);
        matches.emplace_back(idx, ratio);
        if (matches.size() > 5) matches.pop_front();
        if (matches.size() < 4 && best >= .91 * xx) {
          shift = idx;
          gain = ratio;
        }
        std::vector<float> gains;
        for (auto item : matches)
          if (item.first == idx) gains.push_back(item.second);
        if (gains.size() >= 3) {
          std::sort(gains.begin(), gains.end());
          shift = idx;
          gain = gains[gains.size() / 2];
        }
        // Use high-SNR frames only. Estimate room mismatch without
        // retaining PCM or adapting the filter to the near-end voice.
        const double residual = std::max(0., xx - best);
        if (xx > F * 42 * 42) {
          quality.push_back(residual / xx);
          if (quality.size() > 135) quality.pop_front();
          if (quality.size() >= 10) {
            std::vector<double> snapshot(quality.begin(), quality.end());
            auto q = snapshot.begin() + snapshot.size() / 3;
            std::nth_element(snapshot.begin(), q, snapshot.end());
            spread = *q;
          }
        }
        echo = mismatch() ? ((best >= .985 * xx && residual <= F * 400.) || residual <= F * 25.)
                          : ((best >= .995 * xx && residual <= F * 64.) || residual <= F * 3.6 * 3.6);
      }
    }
    for (int j = 0; j < F; j++) est[j] = y[j + shift] * gain;
    return echo;
  }
};
// At startup only, choose the closer of two fixed calibrations using
// the part of the microphone energy explained by the playback signal.
// New background speech cannot supply a filter or change a locked choice.
class ReferencePair {
  Alignment current, prior;
  int compared = 0;
  double vote = 0;
  bool usePrior = false, locked = false;

 public:
  explicit ReferencePair(const char* path) : current(path, 0), prior(path, 1) {}
  bool mismatch() const { return usePrior ? prior.mismatch() : current.mismatch(); }
  bool align(Frame& m, Frame& ref, Frame& predicted) {
    if (locked) return (usePrior ? prior : current).align(m, ref, predicted);
    Frame prev_m = m, prev_ref = ref, prev_pred;
    bool a = current.align(m, ref, predicted);
    bool b = prior.align(prev_m, prev_ref, prev_pred);
    if (std::max(current.fit, prior.fit) >= .84) {
      ++compared;
      vote = .97 * vote + (prior.fit - current.fit) / std::max(.0001, 2. - current.fit - prior.fit);
      if (std::abs(vote) > .33) usePrior = vote > 0;
      locked = std::abs(vote) > 6 || compared >= 36;
    }
    if (!usePrior) return a;
    m = prev_m;
    ref = prev_ref;
    predicted = prev_pred;
    return b;
  }
};
struct Packet {
  uint32_t flags;
  float energy;
  Frame processed;
};
static_assert(sizeof(Packet) == 8 + F * 4);
class Front {
  ReferencePair align;
  SpeexEchoState* cancel = nullptr;
  VadInst* gate = nullptr;
  RoomVad neural;
  kiss_fftr_cfg fft = nullptr;
  int tail = 0, age = 0;
  float recent = 0, last = 0, agc = 15;
  std::deque<float> noise;
  using Bands = std::array<float, 77>;
  Frame taper{};
  Bands leak{};
  Bands levels(const Frame& x) {
    Frame window;
    std::array<kiss_fft_cpx, F / 2 + 1> magnitudes;
    for (int i = 0; i < F; i++) window[i] = x[i] * taper[i];
    kiss_fftr(fft, window.data(), magnitudes.data());
    Bands bands;
    for (int k = 4; k <= 80; k++) {
      float r = magnitudes[k].r, j = magnitudes[k].i;
      bands[k - 4] = std::sqrt(r * r + j * j) / F;
    }
    return bands;
  }
  // Spectral masking is only for detection, never for the ASR signal.
  float otherVoice(const Frame& predicted, const Frame& signal) {
    const Bands p = levels(predicted), s = levels(signal);
    for (int i = 0; i < 77; i++) leak[i] = std::max(leak[i] * .48f, p[i]);
    double sum = 0;
    for (int i = 1; i < 76; i++) {
      const float local = std::max({p[i - 1], p[i], p[i + 1]});
      const float v = std::max(0.f, s[i] - (.33f * local + .11f * leak[i]));
      sum += v * v;
    }
    return std::sqrt(sum) * 2.31;
  }
  float band(const Frame& x) {
    std::array<kiss_fft_cpx, F / 2 + 1> z;
    kiss_fftr(fft, x.data(), z.data());
    double s = 0;
    for (int i = 4; i <= 80; i++) s += z[i].r * z[i].r + z[i].i * z[i].i;
    return std::sqrt(2 * s) / F;
  }

 public:
  Front(const char* model, const char* profile) : align(profile), neural(model) {
    int sr = 16000;
    for (int i = 0; i < F; i++) taper[i] = .5 - .5 * std::cos(2. * M_PI * i / (F - 1));
    cancel = speex_echo_state_init(160, 1600);
    require(cancel && speex_echo_ctl(cancel, SPEEX_ECHO_SET_SAMPLING_RATE, &sr) == 0);
    require(WebRtcVad_Create(&gate) == 0 && WebRtcVad_Init(gate) == 0 &&
            WebRtcVad_set_mode(gate, 2) == 0);
    fft = kiss_fftr_alloc(F, 0, nullptr, nullptr);
    require(fft != nullptr);
  }
  ~Front() {
    if (cancel) speex_echo_state_destroy(cancel);
    if (gate) WebRtcVad_Free(gate);
    std::free(fft);
  }
  Packet process(const int32_t* sums) {
    Frame mic, ref, pred, out, high;
    std::array<int16_t, F> x, y, z;
    for (int i = 0; i < F; i++) {
      require(sums[2 * i] >= -196608 && sums[2 * i] <= 196602 && sums[2 * i + 1] >= -65536 &&
              sums[2 * i + 1] <= 65534);
      mic[i] = sums[2 * i] / 6.f;
      ref[i] = sums[2 * i + 1] * .5f;
    }
    bool echo = align.align(mic, ref, pred);
    float dc = 0;
    if (align.mismatch()) {
      for (int i = 0; i < F; i++) dc += mic[i] - pred[i];
      dc /= F;
    }
    for (int i = 0; i < F; i++) {
      x[i] = sample((mic[i] - pred[i] - dc) * 8.f);
      y[i] = sample(ref[i] * 8.f);
    }
    for (int i : {0, 160}) speex_echo_cancellation(cancel, x.data() + i, y.data() + i, z.data() + i);
    float r = power(ref);
    tail = r > 4 ? 9 : std::max(0, tail - 1);
    const bool active = tail > 0;
    recent = std::max(r, recent * .74f);
    for (int i = 0; i < F; i++) {
      out[i] = active ? z[i] / 8.f : mic[i];
      high[i] = out[i] - .965f * last;
      last = out[i];
    }
    float br = band(ref), bs = band(out), bm = band(mic), e = power(high);
    float gain = std::min(490.f, 1150.f / std::max(e, 2.f));
    for (int i = 0; i < F; i++) x[i] = sample(high[i] * gain);
    const int speech = WebRtcVad_Process(gate, 16000, x.data(), F);
    require(speech >= 0);
    float floor = 1.9f;
    if (noise.size() >= 8) {
      std::vector<float> temp(noise.begin(), noise.end());
      auto pos = temp.begin() + temp.size() / 5;
      std::nth_element(temp.begin(), pos, temp.end());
      floor = std::clamp(*pos, .9f, 18.f);
    }
    if (!active) {
      noise.push_back(std::min(10.f, bs));
      if (noise.size() > 130) noise.pop_front();
    }
    bool strong = bs >= std::max(3.f, 1.9f * floor) && e >= 1.18f;
    if (active)
      strong = bs >= std::max({7.f, floor * 2.7f, .154f * bm, .067f * recent}) &&
               e >= std::max(2.9f, .017f * br);
    age = active ? age + 1 : 0;
    bool soft = active && age >= 20 && bs >= std::max({5.f, floor * 2, .10f * bm, .035f * recent}) &&
                e >= std::max(1.8f, .01f * br);
    bool hit = speech && (strong || soft) && !(active && echo);
    if (active && align.mismatch()) {
      if (otherVoice(pred, out) < std::max({4.6f, 1.85f * floor, .026f * recent, .025f * bm}))
        hit = false;
    } else {
      leak.fill(0.f);
    }
    agc = std::max({bs, agc * .945f, 6.f});
    const float avg = std::accumulate(out.begin(), out.end(), 0.f) / F;
    for (int i = 0; i < F; i++) high[i] = std::clamp((out[i] - avg) * (.095f / agc), -1.f, 1.f);
    const bool talking = neural.accept(high);
    return Packet{uint32_t(hit + 2 * active + 4 * talking + 8 * echo), bs, out};
  }
};
}  // namespace

int frontMain(const char* model, const char* ir) {
  Front f(model, ir);
  std::array<int32_t, F * 2> sums;
  while (fread(sums.data(), 1, sizeof(sums), stdin) == sizeof(sums)) {
    auto p = f.process(sums.data());
    if (fwrite(&p, 1, sizeof(p), stdout) != sizeof(p) || fflush(stdout)) return 3;
  }
  return ferror(stdin) ? 1 : 0;
}
