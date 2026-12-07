<!-- 登录页左侧：Aiofox 的标志、一张「网」的插画（狐狸在网中央，走过的路染成它的颜色）和一句话。
     窄屏上不显示，那时右上角有标志 -->
<template>
  <div class="login-left-view">
    <div class="logo">
      <ArtLogo size="46" />
      <span class="name">{{ AppConfig.systemInfo.name }}</span>
    </div>

    <div class="illustration">
      <svg class="web" viewBox="0 0 560 444" role="img" :aria-label="$t('login.leftView.title')">
        <defs>
          <linearGradient
            id="fox-mark"
            x1="0"
            y1="24"
            x2="0"
            y2="173"
            gradientUnits="userSpaceOnUse"
          >
            <stop offset="0" stop-color="#fbac19" />
            <stop offset="0.25" stop-color="#f88523" />
            <stop offset="0.5" stop-color="#f85922" />
            <stop offset="0.75" stop-color="#f73422" />
            <stop offset="1" stop-color="#fc171b" />
          </linearGradient>
        </defs>

        <!-- 辐条和三圈 -->
        <g class="lines">
          <line
            v-for="(point, index) in spokes"
            :key="`spoke-${index}`"
            class="spoke"
            x1="280"
            y1="222"
            :x2="point.x"
            :y2="point.y"
          />
          <polygon
            v-for="(ring, index) in ringPaths"
            :key="`ring-${index}`"
            class="ring"
            :points="ring"
          />
        </g>

        <!-- 狐狸走过的路，和仍在网上的那一段 -->
        <polyline class="trail" :points="trailPath" />
        <polyline class="trail-crawl" :points="trailPath" pathLength="100" />

        <!-- 节点：走过的染成狐狸的颜色，走到的那个一圈圈亮起来 -->
        <circle
          v-for="node in nodes"
          :key="`node-${node.ring}-${node.index}`"
          class="node"
          :class="{ 'node-seen': isSeen(node) }"
          :cx="node.x"
          :cy="node.y"
          :r="node.ring === 0 ? 5.5 : node.ring === 1 ? 4.4 : 3.6"
          :style="{ '--i': node.ring * SPOKES + node.index }"
        />
        <circle class="pulse" :cx="here.x" :cy="here.y" r="8" />

        <!-- 网中央的 Aiofox -->
        <g class="hub" transform="translate(280 222)">
          <circle r="46" class="hub-disc" />
          <path
            class="hub-mark"
            transform="translate(-45.2 -29.6) scale(0.3)"
            d="M 32 173 L 158 31 C 162.5 26 167 24 174 24 L 214 24 C 223 24 227.5 28 230 36 L 269.5 168 C 270.5 171.5 268.5 173 265 173 L 112 173 L 143 140 L 216 140 L 192 62 L 91 173 Z"
          />
        </g>
      </svg>
    </div>

    <div class="text-wrap">
      <h2>{{ $t('login.leftView.title') }}</h2>
      <p>{{ $t('login.leftView.subTitle') }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
  import AppConfig from '@/config'

  defineOptions({ name: 'LoginLeftView' })

  // 网的几何：CENTER 是网的中心，RADII 是三圈的半径，SPOKES 是辐条数
  const CENTER = { x: 280, y: 222 }
  const RADII = [74, 144, 214]
  const SPOKES = 10

  /** 第 ring 圈上第 index 条辐条处的点 */
  const at = (ring: number, index: number) => {
    const angle = (Math.PI * 2 * index) / SPOKES - Math.PI / 2
    const radius = RADII[ring]
    return {
      x: +(CENTER.x + radius * Math.cos(angle)).toFixed(1),
      y: +(CENTER.y + radius * Math.sin(angle)).toFixed(1)
    }
  }

  /** 每一圈的顶点连成的多边形 */
  const ringPaths = RADII.map((_, ring) =>
    Array.from({ length: SPOKES }, (_, index) => at(ring, index))
      .map((point) => `${point.x},${point.y}`)
      .join(' ')
  )
  const spokes = Array.from({ length: SPOKES }, (_, index) => at(RADII.length - 1, index))
  const nodes = RADII.flatMap((_, ring) =>
    Array.from({ length: SPOKES }, (_, index) => ({ ...at(ring, index), ring, index }))
  )

  // 狐狸从网中央出发、沿着网走过的路：(圈, 辐条)
  const WALK: Array<[number, number]> = [
    [0, 0],
    [0, 1],
    [1, 1],
    [1, 2],
    [2, 2],
    [2, 3]
  ]
  const walk = WALK.map(([ring, index]) => at(ring, index))
  const trailPath = [CENTER, ...walk].map((point) => `${point.x},${point.y}`).join(' ')
  const seen = new Set(WALK.slice(0, -1).map(([ring, index]) => `${ring}-${index}`))
  const here = walk[walk.length - 1]
  const isSeen = (node: { ring: number; index: number }) => seen.has(`${node.ring}-${node.index}`)
</script>

<style lang="scss" scoped>
  .login-left-view {
    --web-line: color-mix(in srgb, var(--art-primary) 24%, transparent);
    --web-node: color-mix(in srgb, var(--art-primary) 55%, transparent);

    position: relative;
    display: none;
    flex-direction: column;
    width: 54%;
    max-width: 880px;
    height: 100%;
    padding: 28px 40px 40px;
    overflow: hidden;
    background:
      radial-gradient(
        58% 48% at 68% 40%,
        color-mix(in srgb, var(--art-primary) 20%, transparent),
        transparent 72%
      ),
      linear-gradient(
        165deg,
        color-mix(in srgb, var(--art-primary) 18%, var(--default-box-color)),
        color-mix(in srgb, var(--art-primary) 6%, var(--default-box-color)) 72%
      );

    @media (width >= 1024px) {
      display: flex;
    }

    /* 深色主题下页面本身是近黑的：左边用主色调出一片深色，和右边分开 */
    .dark & {
      background:
        radial-gradient(
          58% 48% at 68% 40%,
          color-mix(in srgb, var(--art-primary) 46%, transparent),
          transparent 72%
        ),
        linear-gradient(
          165deg,
          color-mix(in srgb, var(--art-primary) 38%, #0a0f1c),
          color-mix(in srgb, var(--art-primary) 16%, #0a0f1c) 78%
        );
    }

    .logo {
      display: flex;
      gap: 10px;
      align-items: center;
      font-size: 20px;
      font-weight: 600;
      color: var(--art-gray-900);
      letter-spacing: 0.2px;
    }

    .illustration {
      display: flex;
      flex: 1;
      align-items: center;
      justify-content: center;
      min-height: 0;
      padding: 12px 0;

      .web {
        width: 100%;
        max-width: 560px;
        height: auto;
        max-height: 100%;
      }
    }

    .text-wrap {
      position: relative;
      max-width: 460px;

      h2 {
        margin: 0;
        font-size: 22px;
        font-weight: 600;
        line-height: 1.4;
        color: var(--art-gray-900);
      }

      p {
        margin: 8px 0 0;
        font-size: 14px;
        line-height: 1.7;
        color: var(--art-gray-600);
      }
    }
  }

  /* 网 */
  .lines {
    fill: none;
    stroke: var(--web-line);
    stroke-width: 1;
    vector-effect: non-scaling-stroke;

    .ring {
      stroke: color-mix(in srgb, var(--art-primary) 32%, transparent);
    }
  }

  .trail,
  .trail-crawl {
    fill: none;
    stroke-linecap: round;
    stroke-linejoin: round;
    vector-effect: non-scaling-stroke;
  }

  .trail {
    opacity: 0.85;
    stroke: #f85922;
    stroke-width: 2.4;
  }

  /* 一小段亮光沿着路爬 */
  .trail-crawl {
    stroke: #ffd08a;
    stroke-dasharray: 7 93;
    stroke-width: 2.4;
    animation: crawl 3.6s linear infinite;
  }

  .node {
    fill: var(--default-box-color);
    stroke: var(--web-node);
    stroke-width: 1.5;
    vector-effect: non-scaling-stroke;
    transform-box: fill-box;
    transform-origin: center;
    animation: node-in 0.5s ease-out both;
    animation-delay: calc(var(--i) * 14ms + 200ms);

    &.node-seen {
      fill: #f85922;
      stroke: #f85922;
    }
  }

  .pulse {
    fill: none;
    stroke: #fc171b;
    stroke-width: 1.5;
    vector-effect: non-scaling-stroke;
    transform-box: fill-box;
    transform-origin: center;
    animation: pulse 2.2s ease-out infinite;
  }

  .hub {
    filter: drop-shadow(0 8px 18px rgb(0 0 0 / 12%));

    .hub-disc {
      fill: var(--default-box-color);
      stroke: color-mix(in srgb, var(--art-primary) 24%, transparent);
      stroke-width: 1;
      vector-effect: non-scaling-stroke;
    }

    .hub-mark {
      fill: url('#fox-mark');
    }
  }

  @keyframes crawl {
    to {
      stroke-dashoffset: -100;
    }
  }

  @keyframes node-in {
    from {
      opacity: 0;
      transform: scale(0);
    }
  }

  @keyframes pulse {
    from {
      opacity: 0.9;
      transform: scale(0.7);
    }

    to {
      opacity: 0;
      transform: scale(2.8);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .login-left-view .web * {
      animation: none;
    }
  }
</style>
