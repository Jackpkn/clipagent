"use client";

import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export interface CopyButtonProps {
  value: string;
  label?: string;
  tooltip?: string;
  className?: string;
}

export function CopyButton({
  value,
  label,
  tooltip = "Copy to clipboard",
  className,
}: CopyButtonProps) {
  const [copied, setCopied] = useState(false);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }

  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Button
            type="button"
            variant="outline"
            size={label ? "sm" : "icon-sm"}
            onClick={handleCopy}
            aria-label={copied ? "Copied" : tooltip}
            className={cn(
              "border-hairline bg-elevated/90 text-ink-secondary hover:border-hairline-strong hover:bg-subtle hover:text-ink cursor-pointer",
              copied && "border-safe/45 text-safe",
              className
            )}
          />
        }
      >
        {copied ? (
          <Check className="size-3.5 text-safe" aria-hidden="true" />
        ) : (
          <Copy className="size-3.5" aria-hidden="true" />
        )}
        {label ? (
          <span className="font-mono text-[11px]">
            {copied ? "Copied" : label}
          </span>
        ) : null}
      </TooltipTrigger>
      <TooltipContent side="top" className="font-mono text-[11px]">
        {copied ? "Copied to clipboard" : tooltip}
      </TooltipContent>
    </Tooltip>
  );
}
