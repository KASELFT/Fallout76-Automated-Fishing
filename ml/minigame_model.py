"""Runtime feature builder and tiny MLP policy for the A/D wedge minigame."""
import numpy as np

FEATURE_DIM = 16
ACTION_RELEASE = 0
ACTION_A = 1   # decrease wedge angle
ACTION_D = 2   # increase wedge angle


def wrap_deg(a):
    return ((float(a) + 180.0) % 360.0) - 180.0


def build_features(err_deg, err_pred_deg, fish_vel, wedge_vel, half_deg,
                   progress, held, fast_fish, rate_deg):
    """Fixed 16-dim observation vector shared by training and runtime."""
    e = wrap_deg(err_deg)
    ep = wrap_deg(err_pred_deg)
    fv = float(fish_vel)
    wv = float(wedge_vel)
    held = str(held) if held else ''
    return np.array([
        np.sin(np.deg2rad(e)), np.cos(np.deg2rad(e)), e / 45.0,
        np.sin(np.deg2rad(ep)), np.cos(np.deg2rad(ep)), ep / 45.0,
        fv / 100.0, wv / 100.0, float(half_deg) / 25.0,
        float(progress) * 2.0 - 1.0,
        1.0 if held == 'A' else 0.0,
        1.0 if held == 'D' else 0.0,
        1.0 if held == '' else 0.0,
        1.0 if fast_fish else 0.0,
        abs(fv) / 100.0,
        float(rate_deg) / 100.0,
    ], dtype=np.float32)


def load_policy(path):
    """Load minigame_policy.npz, returning None on failure."""
    try:
        z = np.load(path)
        return {
            'W1': z['W1'].astype(np.float32),
            'b1': z['b1'].astype(np.float32),
            'W2': z['W2'].astype(np.float32),
            'b2': z['b2'].astype(np.float32),
            'mean': z['mean'].astype(np.float32),
            'std': z['std'].astype(np.float32),
            'path': str(path),
        }
    except Exception:
        return None


def predict_policy(policy, features, temperature=1.0):
    """Return (action:int, confidence:float, probs)."""
    x = (np.asarray(features, dtype=np.float32) - policy['mean']) / policy['std']
    z1 = x @ policy['W1'] + policy['b1']
    a1 = np.maximum(0.0, z1)
    logit = (a1 @ policy['W2'] + policy['b2']).reshape(-1)
    logit = logit * float(temperature)
    logit = logit - logit.max()
    e = np.exp(np.clip(logit, -30.0, 30.0))
    probs = e / max(1e-9, float(e.sum()))
    act = int(np.argmax(probs))
    return act, float(probs[act]), probs
